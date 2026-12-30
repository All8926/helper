"""插件发现、独立消息队列和生命周期管理。"""
from __future__ import annotations

import copy
import importlib.util
import json
import logging
import queue
import sys
import threading
import types
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from .config import validate_name
from .sdk import PluginContext, LegacyService
from .speech import SpeechController
from .plugin_sources import PluginSources
from .scheduled_actions import actions_from_manifest, validate_params

logger = logging.getLogger("Plugins")


class ScheduledService:
    """将定时回调绑定到触发时的微信连接和收发白名单。"""
    METHODS = {'send_text', 'send_image', 'send_file', 'send_video', 'send_voice', 'send_emoticon',
               'send_at_text', 'export_emoticons', 'group_members', 'group_member_name',
               'group_member_role', 'contacts', 'accept_friend'}
    SENDS = {'send_text', 'send_image', 'send_file', 'send_video', 'send_voice', 'send_emoticon', 'send_at_text'}

    def __init__(self, service, session, allowlist, valid):
        self._service, self._session, self._allowlist = service, session, frozenset(allowlist)
        self._valid = valid

    def __getattr__(self, name):
        if name not in self.METHODS:
            raise AttributeError(name)
        method = getattr(self._service, name)
        def call(*args, **kwargs):
            if not self._valid():
                raise RuntimeError('定时任务已取消或停止')
            requested = kwargs.get('expected_session')
            if requested is not None and requested != self._session:
                raise RuntimeError('定时任务所属的微信连接已变化')
            if name in self.SENDS and self._allowlist and (not args or args[0] not in self._allowlist):
                raise RuntimeError('目标不在收发白名单中')
            kwargs['expected_session'] = self._session
            return method(*args, **kwargs)
        return call


CONCURRENCY = ("serial", "chat")
# 按会话并行的插件最多同时处理这么多个会话，其余会话排队。
CHAT_WORKERS = 8


@dataclass(frozen=True)
class PluginSpec:
    name: str
    path: Path
    api: str
    description: str
    requires: frozenset
    message_types: frozenset = frozenset({1})
    default_enabled: bool = True
    # serial：所有消息排一条队。chat：同一个会话里按顺序，不同会话同时处理。
    concurrency: str = "serial"


class CallbackGate:
    """按会话并行的插件用它代替回调锁。

    回调可以同时进。重载和停用用 acquire 等里面的回调都出来，等的时候不放新的进。"""

    def __init__(self):
        self._changed = threading.Condition()
        self._inside = {}
        self._closing = 0

    def enter(self, timeout=None):
        me = threading.get_ident()
        with self._changed:
            if not self._changed.wait_for(lambda: not self._closing or me in self._inside, timeout):
                return False
            self._inside[me] = self._inside.get(me, 0) + 1
            return True

    def leave(self):
        me = threading.get_ident()
        with self._changed:
            if self._inside.get(me, 0) <= 1:
                self._inside.pop(me, None)
            else:
                self._inside[me] -= 1
            self._changed.notify_all()

    def acquire(self, timeout=-1):
        """等别的线程里的回调都结束。自己正在回调里时不用等自己。timeout 为 0 表示不等。"""
        me = threading.get_ident()
        with self._changed:
            self._closing += 1
            if self._changed.wait_for(lambda: not any(owner != me for owner in self._inside),
                                      None if timeout < 0 else timeout):
                return True
            self._closing -= 1
            self._changed.notify_all()
            return False

    def release(self):
        with self._changed:
            self._closing -= 1
            self._changed.notify_all()


class ChatLanes:
    """同一个会话的消息按到达顺序一条一条处理，不同会话同时处理。

    有消息时才起线程，处理完就退出。一个会话在等模型时，别的会话照常回复。"""

    def __init__(self, handle, name, *, workers=CHAT_WORKERS, capacity=128):
        self._handle, self._name = handle, name
        self._limit, self._capacity = workers, capacity
        self._changed = threading.Condition()
        self._waiting = {}
        self._ready = deque()
        self._busy = set()
        self._workers = 0
        self._size = 0

    def put(self, message):
        """排进这条消息所属会话的队尾。积压太多时返回 False，这条不收。"""
        chat = getattr(message, "chat_id", "") or ""
        with self._changed:
            if self._size >= self._capacity:
                return False
            rows = self._waiting.get(chat)
            if rows is None:
                rows = self._waiting[chat] = deque()
            rows.append(message)
            self._size += 1
            if chat not in self._busy and len(rows) == 1:
                self._ready.append(chat)
            if self._workers < min(self._limit, len(self._ready) + len(self._busy)):
                self._workers += 1
                threading.Thread(target=self._work, name=f"Plugin.{self._name}.chat", daemon=True).start()
        return True

    def _work(self):
        while True:
            with self._changed:
                if not self._ready:
                    self._workers -= 1
                    self._changed.notify_all()
                    return
                chat = self._ready.popleft()
                rows = self._waiting[chat]
                message = rows.popleft()
                self._size -= 1
                self._busy.add(chat)
            try:
                self._handle(message)
            finally:
                with self._changed:
                    self._busy.discard(chat)
                    if rows:
                        # 这个会话还有消息时排到队尾，让别的会话先轮到。
                        self._ready.append(chat)
                    else:
                        self._waiting.pop(chat, None)

    def drain(self):
        """等正在处理和还在排队的消息都处理完。"""
        with self._changed:
            self._changed.wait_for(lambda: not self._workers)


class PluginRecord:
    def __init__(self, spec, instance, context, module_name, queue_size):
        self.spec, self.instance, self.context = spec, instance, context
        self.module_name = module_name
        self.queue = queue.Queue(maxsize=queue_size)
        self.stop_event = threading.Event()
        by_chat = getattr(spec, "concurrency", "serial") == "chat"
        self.lanes = ChatLanes(self._handle_in_lane, spec.name, capacity=queue_size) if by_chat else None
        self.callback_lock = CallbackGate() if by_chat else threading.RLock()
        self._counting = threading.Lock()
        self.active = True
        self.handled = self.errors = self.dropped = 0
        self.last_error = ""
        self.thread = threading.Thread(target=self._run, name=f"Plugin.{spec.name}", daemon=True)

    def enqueue(self, message):
        if not self.active:
            return
        try:
            self.queue.put_nowait(message)
        except queue.Full:
            self._note_dropped()

    def _note_dropped(self):
        with self._counting:
            self.dropped += 1
            dropped = self.dropped
        if dropped == 1 or dropped % 100 == 0:
            self.context.logger.warning("插件队列已满，累计丢弃 %d 条", dropped)

    def _call(self, message):
        try:
            if self.spec.api == "legacy":
                service = LegacyService(self.context._service, message.session_id)
                self.instance.on_message(message.protocol, copy.deepcopy(dict(message.data)), service)
            else:
                self.instance.on_message(message, self.context)
            with self._counting:
                self.handled += 1
        except BaseException as error:
            with self._counting:
                self.errors += 1
                self.last_error = str(error)
            self.context.logger.exception("插件处理消息失败；继续处理后续消息")

    def _handle_in_lane(self, message):
        try:
            self.callback_lock.enter()
            try:
                if self.active:
                    self._call(message)
            finally:
                self.callback_lock.leave()
        finally:
            self.queue.task_done()

    def _run(self):
        try:
            while not self.stop_event.is_set():
                try:
                    message = self.queue.get(timeout=0.2)
                except queue.Empty:
                    continue
                if self.lanes is not None:
                    # 交给这个会话自己的队列。处理完才算这条消息结束。
                    if not self.lanes.put(message):
                        self._note_dropped()
                        self.queue.task_done()
                    continue
                try:
                    with self.callback_lock:
                        if self.active:
                            self._call(message)
                finally:
                    self.queue.task_done()
        finally:
            if self.lanes is not None:
                # 和串行插件一样，等手上的回调返回后再释放资源。
                self.lanes.drain()
            self.unload()

    def begin_scheduled(self, timeout):
        """定时动作开始前占位。串行插件和消息回调排队；按会话并行的插件只和重载、停用互斥。"""
        if self.lanes is None:
            return self.callback_lock.acquire(timeout=timeout)
        return self.callback_lock.enter(timeout)

    def end_scheduled(self):
        if self.lanes is None:
            self.callback_lock.release()
        else:
            self.callback_lock.leave()

    def unload(self):
        try:
            if self.spec.api == "v1" and callable(getattr(self.instance, "on_unload", None)):
                self.instance.on_unload(self.context)
        except (Exception, SystemExit):
            self.context.logger.exception("插件资源释放失败")
        finally:
            for name in list(sys.modules):
                if name == self.module_name or name.startswith(self.module_name + "."):
                    sys.modules.pop(name, None)

    def deactivate(self, *, force=False):
        # 热重载遇到正在执行的长回调时保留原插件，避免两份实例同时回复。
        acquired = self.callback_lock.acquire(timeout=0 if force else 2)
        if not acquired and not force:
            raise RuntimeError(f"插件 {self.spec.name} 正在处理消息，请稍后重试")
        try:
            self.active = False
            self.stop_event.set()
        finally:
            if acquired:
                self.callback_lock.release()

    def join(self):
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            self.context.logger.warning("插件退出仍在等待回调或 on_unload；主程序继续清理连接")


class PluginManager:
    def __init__(self, directory, store, service, capabilities, queue_size=128, *, member_store=None):
        self.directory = Path(directory).resolve()
        self.sources = PluginSources(self.directory, store.path.parent)
        self.store, self.service = store, service
        self.capabilities = frozenset(capabilities)
        self.queue_size = queue_size
        self._lock = threading.RLock()
        self.records = {}
        self.load_errors = {}
        self.config = store.load()
        self.member_store = member_store
        self.speech = SpeechController(
            self.store.path.parent / self.config.get("tts_config_file", "tts_config.json"),
            self.store.path.parent / ".runtime/tts", member_store, lambda: self.is_active("voice_reply"))

    def is_active(self, name):
        with self._lock:
            record = self.records.get(name)
            return bool(record and record.active)

    def discover(self):
        specs = {}
        for directory in sorted(self.directory.iterdir()):
            if not directory.is_dir() or directory.name.startswith("_"):
                continue
            path = directory / "__init__.py"
            if not path.is_file():
                continue
            try:
                name = validate_name(directory.name)
                directory = self.sources.path(name)
                path = directory / "__init__.py"
                manifest_path = directory / "plugin.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig")) if manifest_path.exists() else {}
                api = manifest.get("api", "v1")
                requires = manifest.get("requires", ["text.receive"])
                message_types = manifest.get("message_types", [1])
                default_enabled = manifest.get("default_enabled", True)
                if type(default_enabled) is not bool:
                    raise ValueError("plugin.json 的 default_enabled 必须是布尔值")
                if api not in ("v1", "legacy") or not isinstance(requires, list) or not all(isinstance(x, str) for x in requires):
                    raise ValueError("plugin.json 的 api / requires 不合法")
                if (not isinstance(message_types, list) or not message_types or
                        any(type(value) is not int or value <= 0 for value in message_types)):
                    raise ValueError("plugin.json 的 message_types 必须是非空正整数列表")
                concurrency = manifest.get("concurrency", "serial")
                if concurrency not in CONCURRENCY:
                    raise ValueError("plugin.json 的 concurrency 只能是 serial 或 chat")
                specs[name] = PluginSpec(name, path, api, str(manifest.get("description", "")),
                                         frozenset(requires), frozenset(message_types), default_enabled, concurrency)
            except Exception as error:
                self.load_errors[directory.name] = str(error)
                logger.error("插件 %s 无法发现：%s", directory.name, error)
        return specs

    def _prepare(self, spec):
        missing = spec.requires - self.capabilities
        if missing:
            raise RuntimeError(f"缺少后端能力：{', '.join(sorted(missing))}")
        options = self.config.get("plugins", {}).get(spec.name, {})
        context = PluginContext(spec.name, options, self.service, self.capabilities,
                                llm_config_path=self.store.path.parent / self.config.get("llm_config_file", "llm_config.json"),
                                decision_config_path=self.store.path.parent / self.config.get("decision_config_file", "decision_config.json"),
                                memory_config_path=self.store.path.parent / self.config.get("memory_config_file", "memory_config.json"),
                                member_store=self.member_store, speech=self.speech, plugin_active=self.is_active,
                                usage_path=self.store.path.parent / ".runtime" / "token_usage.json",
                                phrase_config_path=self.store.path.parent / self.config.get("phrase_config_file", "phrase_config.json"))
        context.project_root = self.directory.parent
        # 每次使用独立模块名并重新编译源文件，热重载不复用旧入口字节码。
        if "_wxbot_plugins" not in sys.modules:
            package = types.ModuleType("_wxbot_plugins")
            package.__path__ = [str(self.directory)]
            sys.modules[package.__name__] = package
        module_name = f"_wxbot_plugins.{spec.name}_{uuid.uuid4().hex}"
        module_spec = importlib.util.spec_from_file_location(module_name, spec.path,
                                                            submodule_search_locations=[str(spec.path.parent)])
        module = importlib.util.module_from_spec(module_spec)
        sys.modules[module_name] = module
        record = None
        try:
            exec(compile(spec.path.read_bytes(), str(spec.path), "exec"), module.__dict__)
            instance = module.Plugin()
            if not callable(getattr(instance, "on_message", None)):
                raise TypeError("Plugin 必须实现 on_message")
            record = PluginRecord(spec, instance, context, module_name, self.queue_size)
            if spec.api == "v1" and callable(getattr(instance, "on_load", None)):
                instance.on_load(context)
            return record
        except BaseException:
            if record is not None:
                record.unload()
            else:
                for name in list(sys.modules):
                    if name == module_name or name.startswith(module_name + "."):
                        sys.modules.pop(name, None)
            raise

    def load_one(self, name):
        validate_name(name)
        spec = self.discover().get(name)
        if spec is None:
            raise ValueError(f"未找到插件：{name}")
        candidate = self._prepare(spec)
        previous = self.records.get(name)
        try:
            with self._lock:
                if previous is not None:
                    previous.deactivate()
                self.records[name] = candidate
                candidate.thread.start()
            if previous is not None:
                previous.join()
            self.load_errors.pop(name, None)
            logger.info("已加载插件：%s (%s)", name, spec.api)
        except Exception:
            candidate.unload()
            raise

    def disable(self, name, *, persist=True):
        validate_name(name)
        with self._lock:
            record = self.records.get(name)
            if record is not None:
                record.deactivate()
            if persist:
                try:
                    self.config = self.store.set_enabled(name, False)
                except Exception:
                    # 回调已停止，明确报告配置保存错误；不会重新启动半关闭实例。
                    self.records.pop(name, None)
                    raise
            self.records.pop(name, None)
        if record is not None:
            record.join()
        logger.info("已停用插件：%s", name)

    def enable(self, name):
        if name not in self.discover():
            raise ValueError(f"未找到插件：{name}")
        self.config = self.store.set_enabled(name, True)
        self.load_one(name)

    def reload(self, name=None):
        self.config = self.store.load()
        self.speech.path = self.store.path.parent / self.config.get("tts_config_file", "tts_config.json")
        specs = self.discover()
        if name is not None:
            validate_name(name)
            if name not in specs and name not in self.records:
                raise ValueError(f"未找到插件：{name}")
        targets = [name] if name else sorted(set(specs) | set(self.records))
        for target in targets:
            try:
                if target not in specs or not self.config.get("plugins", {}).get(target, {}).get("enabled", specs[target].default_enabled):
                    self.disable(target, persist=False)
                else:
                    self.load_one(target)
            except (Exception, SystemExit) as error:
                self.load_errors[target] = str(error)
                logger.exception("插件 %s 加载失败，其他插件继续运行", target)

    def dispatch(self, message, *, only=None, required=None):
        disabled = frozenset()
        chat_id = getattr(message, "chat_id", "")
        group = bool(getattr(message, "is_group", False) or str(chat_id).endswith("@chatroom"))
        if group and self.member_store is not None:
            try:
                disabled = self.member_store.disabled_plugins(chat_id)
            except Exception:
                disabled = frozenset()
        with self._lock:
            records = tuple(self.records.values())
        for record in records:
            if record.spec.name in disabled:
                continue
            if ((only is None or record.spec.name == only) and message.type in record.spec.message_types and
                    (required is None or (record.spec.api == "v1" and required in record.spec.requires))):
                record.enqueue(message)

    def run_scheduled(self, action_id, params, session, allowlist, valid=lambda: True):
        parts = action_id.split('.') if isinstance(action_id, str) else []
        if len(parts) != 3 or parts[0] != 'plugin':
            raise ValueError('定时动作不存在')
        name = validate_name(parts[1])
        with self._lock:
            record = self.records.get(name)
        if record is None:
            raise RuntimeError('对应插件未启用或未加载')
        # 串行插件里和普通回调排队；重载/停用时不能同时执行两个实例。
        if not record.begin_scheduled(2):
            raise RuntimeError('插件正忙，跳过定时动作')
        try:
            if not record.active or not self.service.session_is_current(session) or not valid():
                raise RuntimeError('插件或微信连接已停止')
            manifest_path = record.spec.path.parent / 'plugin.json'
            manifest = json.loads(manifest_path.read_text(encoding='utf-8-sig'))
            action = next((item for item in actions_from_manifest(name, manifest) if item['id'] == action_id), None)
            if action is None:
                raise ValueError('插件已不提供这个定时动作')
            values = validate_params(action, params)
            callback = getattr(record.instance, action['method'], None)
            if not callable(callback):
                raise ValueError('插件定时动作没有对应方法')
            context = copy.copy(record.context)
            context._service = ScheduledService(self.service, session, allowlist, valid)
            context.session_id = session
            result = callback(values, context)
            if result is False:
                raise RuntimeError('插件报告任务未完成')
            return result
        finally:
            record.end_scheduled()

    def status(self):
        specs = self.discover()
        with self._lock:
            rows = []
            for name in sorted(set(specs) | set(self.records)):
                record = self.records.get(name)
                spec = specs.get(name)
                missing = spec.requires - self.capabilities if spec else frozenset()
                rows.append({"name": name, "active": bool(record and record.active),
                             "description": spec.description if spec else record.spec.description,
                             "enabled": self.config.get("plugins", {}).get(name, {}).get("enabled", spec.default_enabled if spec else True),
                             "api": spec.api if spec else "unknown", "missing_capabilities": sorted(missing),
                             "handled": record.handled if record else 0, "errors": record.errors if record else 0,
                             "dropped": record.dropped if record else 0,
                             "error": self.load_errors.get(name) or (record.last_error if record else "")})
            return rows

    def shutdown(self):
        with self._lock:
            records = tuple(self.records.values())
            self.records.clear()
            for record in records:
                record.deactivate(force=True)
        self.speech.close()
        for record in records:
            record.join()
