"""按群音色、取消竞态、合成回退和临时文件生命周期。"""
import io
import json
from pathlib import Path
from unittest.mock import Mock, patch
import unittest

import test_chat_summary as daily
from fake_llm import FakeLLM
from test_tts import wav
from plugins.voice_reply import Plugin
from plugins.mention_chat import Plugin as ChatPlugin
from wxbot_framework.dialogue import voice_state
from wxbot_framework.members import SnapshotExpired
from wxbot_framework.speech import SpeechController, deliver_model_reply, prefer_voice, speech_chunks
from wxbot_framework.text import own_group_command
from wxbot_framework.tts import TTSError, Voice, VoicePage

ROOM, OTHER_ROOM, CAT = daily.ROOM, daily.OTHER_ROOM, daily.CAT
FIRST, SECOND = Voice('a' * 32, '测试甲'), Voice('b' * 32, '测试乙')


class SpeechTests(unittest.TestCase):
    setUp = daily.DailySummaryTests.setUp
    tearDown = daily.DailySummaryTests.tearDown
    new_store = daily.DailySummaryTests.new_store
    message = daily.DailySummaryTests.message
    model = daily.DailySummaryTests.model

    def setup_speech(self):
        self.active = True
        self.speech = SpeechController(self.root / 'tts.json', self.root / 'tts', self.store, lambda: self.active)
        self.client = Mock(default_voice=FIRST.name, max_chars_per_clip=20)
        self.client.voices.return_value = (FIRST, SECOND)
        self.client.public_voices.return_value = VoicePage((), 1, 10, False)
        self.client.accepts.side_effect = lambda value: isinstance(value, str) and len(value) == 32 and set(value) <= set('0123456789abcdef')
        self.client.synthesize.return_value = wav()
        with patch('wxbot_framework.speech.open_tts', return_value=self.client):
            self.speech.reload()
        self.ctx._speech = self.speech
        self.store.apply_personalities([
            {"name": "卑微", "layers": {"声口": "让。"}, "previous": "卑微"},
            {"name": "夸夸", "layers": {"声口": "夸。"}, "previous": "夸夸"},
        ])
        self.voice_paths = []

        def send_voice(room, path):
            self.assertTrue(Path(path).exists())
            self.voice_paths.append(Path(path))
            self.backend.sent.append((room, 'voice'))
            return True

        self.backend.send_voice = send_voice
        self.backend.send_at_text = lambda room, text, ids: self.backend.sent.append((room, text, ids)) or True

    def test_selection_persists_and_isolated_by_group_and_account(self):
        self.setup_speech()
        chosen = self.speech.select(ROOM, SECOND.name)
        self.assertEqual(self.new_store().voice_selection(ROOM), chosen)
        self.assertEqual(self.speech.selected(OTHER_ROOM)[1], FIRST)
        self.assertEqual(self.new_store('wxid_other_robot').voice_selection(ROOM).voice_id, '')
        self.store.clear(ROOM)
        self.assertEqual(self.store.voice_selection(ROOM), chosen)
        self.speech.select(ROOM, '关闭')
        deliver_model_reply(self.ctx, self.message('提问'), '文字回答')
        self.client.synthesize.assert_not_called()
        self.assertEqual(self.backend.sent[-1][1], '文字回答')

    def test_sing_keeps_breeze_tag_and_drops_it_for_doubao(self):
        self.setup_speech()
        self.speech.select(ROOM, FIRST.name)
        self.client.sings = True
        self.client.sing_prefix = "[唱歌]"
        self.client.sing_instructions = "慢一点"
        self.assertTrue(self.speech.can_sing())
        self.assertTrue(self.speech.sing(self.ctx, self.message("唱"), "夜空"))
        self.client.synthesize.assert_called_once_with(
            "[唱歌]夜空", FIRST.id, instructions="慢一点", guidance_scale=2)
        self.client.synthesize.reset_mock()
        self.client.sing_prefix = ""
        self.client.sing_instructions = "唱歌"
        self.assertTrue(self.speech.sing(self.ctx, self.message("唱"), "夜空"))
        self.client.synthesize.assert_called_once_with("夜空", FIRST.id, instructions="唱歌", guidance_scale=None)

    def test_success_sends_only_voice_and_removes_temporary_audio(self):
        self.setup_speech()
        deliver_model_reply(self.ctx, self.message('提问'), '这是模型生成的回答。', display_name='测试成员')
        self.assertEqual(self.backend.sent, [(ROOM, 'voice')])
        self.assertFalse(self.voice_paths[0].exists())
        self.client.synthesize.assert_called_once_with('这是模型生成的回答。', FIRST.id)

    def test_synthesis_failure_falls_back_before_any_voice_is_sent(self):
        self.setup_speech()
        self.client.synthesize.side_effect = TTSError('模拟接口失败')
        deliver_model_reply(self.ctx, self.message('提问'), '文字回答', display_name='测试成员')
        self.assertEqual(len(self.backend.sent), 1)
        self.assertIn('文字回答', self.backend.sent[0][1])
        self.assertEqual(list((self.root / 'tts').rglob('*.wav')), [])

    def test_uncertain_native_send_is_not_retried_as_text(self):
        self.setup_speech()
        self.backend.send_voice = Mock(return_value=False)
        with self.assertRaises(RuntimeError):
            deliver_model_reply(self.ctx, self.message('提问'), '回答')
        self.assertEqual(self.backend.sent, [])
        self.assertEqual(list((self.root / 'tts').rglob('*.wav')), [])

    def test_voice_switch_disable_clear_personality_and_disconnect_cancel_inflight_audio(self):
        for change in ('voice', 'disable', 'clear', 'personality', 'disconnect', 'shutdown'):
            with self.subTest(change=change):
                self.setup_speech()
                self.store.set_voice(ROOM, FIRST.id, FIRST.name)
                message = self.message('问题', sequence=len(self.backend.sent) + 1)
                self.store.record(message)
                snapshot = self.store.conversation_snapshot(message)
                personality = self.store.personality(ROOM)

                def synthesize(*_):
                    if change == 'voice': self.speech.select(ROOM, SECOND.name)
                    elif change == 'disable': self.active = False
                    elif change == 'clear': self.store.clear(ROOM)
                    elif change == 'personality': self.store.set_personality(ROOM, '夸夸' if personality.name != '夸夸' else '卑微')
                    elif change == 'disconnect': self.service.cancel_pending()
                    else: self.speech.close()
                    return wav()

                self.client.synthesize.side_effect = synthesize
                with self.assertRaises(SnapshotExpired):
                    deliver_model_reply(self.ctx, message, '回答',
                                        delivery_guard=lambda: self.ctx.response_guard(snapshot, personality))
                self.assertEqual(self.backend.sent, [])
                self.assertEqual(list((self.root / 'tts').rglob('*.wav')), [])
                if change == 'disconnect':
                    self.service.close()
                    self.service.bind(self.backend)

    def test_commands_list_switch_unknown_and_disable_are_plain_text(self):
        self.setup_speech()
        plugin = Plugin()
        plugin.members = self.store
        for text in ('/查看音色', '/音色 测试乙', '/音色 不存在', '/音色 关闭'):
            plugin.on_message(self.message(text), self.ctx)
        self.assertIn(FIRST.name, self.backend.sent[0][1])
        self.assertIn('测试乙', self.backend.sent[1][1])
        self.assertIn('未找到', self.backend.sent[2][1])
        self.assertIn('文字回复', self.backend.sent[3][1])
        self.assertEqual(self.speech.selected(OTHER_ROOM)[1], FIRST)
        self.client.synthesize.assert_not_called()
        self.assertTrue(own_group_command('/查看音色'))
        self.assertTrue(own_group_command('/音色 测试乙'))
        self.assertTrue(own_group_command('/语音 自动'))
        self.assertTrue(own_group_command('/切换音色 男生音'))

    def test_voice_library_switches_by_name_without_calling_the_provider(self):
        from wxbot_framework.room_behavior import BehaviorError
        self.setup_speech()
        plugin = Plugin()
        plugin.members = self.store
        plugin.on_message(self.message('/切换音色'), self.ctx)
        self.assertIn('空的', self.backend.sent[-1][1])
        male, female = 'C' * 32, 'zh_male_m191_uranus_bigtts'
        self.store.apply_voice_library([
            {'name': '男生音', 'voice_id': male},
            {'name': '女生音', 'voice_id': female},
        ])
        self.assertEqual(self.new_store().voice_library, [
            {'name': '男生音', 'voice_id': 'c' * 32, 'enabled': True},
            {'name': '女生音', 'voice_id': female, 'enabled': True},
        ])
        with self.assertRaises(BehaviorError):
            self.store.apply_voice_library([{'name': '坏', 'voice_id': 'nope'}])
        plugin.on_message(self.message('/切换音色 男生音'), self.ctx)
        state = self.store.voice_selection(ROOM)
        self.assertEqual((state.voice_id, state.name, state.enabled, state.mode), ('c' * 32, '男生音', True, 'always'))
        self.assertIn('男生音', self.backend.sent[-1][1])
        self.client.voices.assert_not_called()
        self.client.public_voices.assert_not_called()
        plugin.on_message(self.message('/语音 自动'), self.ctx)
        plugin.on_message(self.message('/切换音色 女生音'), self.ctx)
        state = self.store.voice_selection(ROOM)
        self.assertEqual((state.voice_id, state.name, state.mode), (female, '女生音', 'auto'))
        plugin.on_message(self.message('/切换音色 没有'), self.ctx)
        self.assertIn('没有', self.backend.sent[-1][1])
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, female)
        self.assertEqual(self.store.voice_selection(OTHER_ROOM).voice_id, '')
        plugin.on_message(self.message('/查看音色'), self.ctx)
        self.assertIn('音色库：男生音、女生音', ''.join(row[1] for row in self.backend.sent))

    def test_closed_library_voice_cannot_be_switched_and_is_left_out_of_replies(self):
        self.setup_speech()
        plugin = Plugin()
        plugin.members = self.store
        male, female = 'c' * 32, 'd' * 32
        self.store.apply_voice_library([
            {'name': '男生音', 'voice_id': male, 'enabled': False},
            {'name': '女生音', 'voice_id': female},
        ])
        plugin.on_message(self.message('/切换音色'), self.ctx)
        self.assertIn('女生音', self.backend.sent[-1][1])
        self.assertNotIn('男生音', self.backend.sent[-1][1])
        plugin.on_message(self.message('/切换音色 男生音'), self.ctx)
        self.assertIn('已关闭', self.backend.sent[-1][1])
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, '')
        plugin.on_message(self.message('/切换音色 女生音'), self.ctx)
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, female)
        self.store.apply_voice_library([
            {'name': '男生音', 'voice_id': male, 'enabled': False},
            {'name': '女生音', 'voice_id': female, 'enabled': False},
        ])
        state, voice = self.speech.selected(ROOM)
        self.assertTrue(state.enabled)
        self.assertEqual(state.voice_id, female)
        self.assertIsNone(voice)
        self.assertFalse(self.speech.reply(self.ctx, self.message('说一句'), '说一句'))
        plugin.on_message(self.message('/查看音色'), self.ctx)
        listed = self.backend.sent[-1][1]
        self.assertNotIn('音色库：', listed)
        self.assertIn('音色库已关闭', listed)
        plugin.on_message(self.message('/切换音色'), self.ctx)
        self.assertIn('都已关闭', self.backend.sent[-1][1])

    def test_voice_command_changes_mode_and_keeps_the_voice(self):
        self.setup_speech()
        plugin = Plugin()
        plugin.members = self.store
        plugin.on_message(self.message('/语音 开启'), self.ctx)
        self.assertIn('请先用 /音色', self.backend.sent[-1][1])
        plugin.on_message(self.message('/音色 测试甲'), self.ctx)
        plugin.on_message(self.message('/语音 自动'), self.ctx)
        state = self.store.voice_selection(ROOM)
        self.assertEqual((state.enabled, state.mode, state.voice_id), (True, 'auto', FIRST.id))
        self.assertIn('自动', self.backend.sent[-1][1])
        plugin.on_message(self.message('/语音 关闭'), self.ctx)
        self.assertFalse(self.store.voice_selection(ROOM).enabled)
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, FIRST.id)
        plugin.on_message(self.message('/语音 开启'), self.ctx)
        state = self.store.voice_selection(ROOM)
        self.assertEqual((state.enabled, state.mode, state.name), (True, 'always', FIRST.name))
        plugin.on_message(self.message('/语音'), self.ctx)
        self.assertIn('本群语音回复：开启', self.backend.sent[-1][1])
        plugin.on_message(self.message('/语音 随便'), self.ctx)
        self.assertIn('/语音 开启', self.backend.sent[-1][1])

    def test_mention_model_output_uses_speech_and_keeps_personality_context(self):
        self.setup_speech()
        self.store.record(self.message('今天写代码'))
        msg = self.message('@机器人\u2005评价一下', sequence=11,
                           data={'is_at_self': True, 'at_members': [daily.ROBOT]})
        self.store.record(msg)
        self.ctx._llm = FakeLLM(chat=Mock(return_value='继续保持。'))
        plugin = ChatPlugin()
        plugin.on_load(self.ctx)
        plugin.on_message(msg, self.ctx)
        self.client.synthesize.assert_called_once_with('继续保持。', FIRST.id)
        self.assertEqual(self.backend.sent[-1], (ROOM, 'voice'))
        payloads = [call.args[1] for call in self.ctx._llm.chat.call_args_list]
        self.assertTrue(payloads)
        self.assertIn('今天写代码', json.dumps(payloads[-1], ensure_ascii=False))

    def test_auto_mode_follows_the_model_unless_the_line_should_be_read(self):
        self.assertFalse(prefer_voice('看这个 https://example.com', True, 'auto', 160))
        self.assertFalse(prefer_voice('订单号 13800138000', True, 'auto', 160))
        self.assertFalse(prefer_voice('好的', None, 'auto', 160))
        self.assertTrue(prefer_voice('啊' * 300, True, 'auto', 160))
        self.assertFalse(prefer_voice('啊' * 500, True, 'auto', 160))
        self.assertTrue(prefer_voice('很长的一段也照样念', False, 'always', 4))
        self.setup_speech()
        self.speech.select(ROOM, FIRST.name)
        self.speech.select(ROOM, '自动')
        deliver_model_reply(self.ctx, self.message('提问'), '继续保持。', speak=True)
        self.assertEqual(self.backend.sent, [(ROOM, 'voice')])
        deliver_model_reply(self.ctx, self.message('再问', sequence=2), '看 https://example.com/a', speak=True)
        self.assertIn('https://example.com/a', self.backend.sent[-1][1])
        self.assertEqual(self.client.synthesize.call_count, 1)
        ask = '你开口说话' + '呀' * 180
        self.store.record(self.message(ask, sequence=2))
        self.ctx._llm = FakeLLM(chat=Mock(return_value='我念给你听。'), decision={'enabled': True, 'api_key': 'k'})
        plugin = ChatPlugin()
        plugin.on_load(self.ctx)
        try:
            # 默认语音门槛 0.6：0.65 念出来，0.55 发文字。
            for sequence, chance, voiced in ((3, 0.65, 2), (4, 0.55, 2)):
                msg = self.message('@机器人\u2005讲一下', sequence=sequence,
                                   data={'is_at_self': True, 'at_members': [daily.ROBOT]})
                self.store.record(msg)
                answer = io.BytesIO(json.dumps({'answers': {'voice': {'noul': chance}}}).encode())
                with patch('wxbot_framework.llm.urlopen', return_value=answer) as call:
                    plugin.on_message(msg, self.ctx)
                body = json.loads(call.call_args.args[0].data)
                self.assertIn('voice', body['questions'])
                self.assertIn('最近的聊天', body['questions']['voice']['criteria']['true'])
                self.assertEqual(body['state']['message'], '讲一下')
                self.assertEqual(body['state']['reply'], '我念给你听。')
                self.assertIn(ask, [line['text'] for line in body['state']['transcript']])
                self.assertLessEqual(len(body['state']['transcript']), 8)
                self.assertEqual(self.client.synthesize.call_count, voiced)
            self.assertIn('我念给你听。', self.backend.sent[-1][1])
        finally:
            plugin.on_unload(self.ctx)
        long_reply = voice_state('当前这句不截断' * 30, '回' * 400,
                                 [{'text': '第%d句' % index, 'speaker': '测试成员',
                                   'received_at': '2026-10-10T04:00:%02d+00:00' % index} for index in range(9)],
                                 daily.ROBOT)
        self.assertEqual(long_reply['message'], '当前这句不截断' * 30)
        self.assertEqual(len(long_reply['reply']), 300)
        self.assertEqual([line['text'] for line in long_reply['transcript']], ['第%d句' % index for index in range(1, 9)])

    def test_chunks_do_not_lose_text(self):
        text = '第一句话。第二句话！第三句话很长很长很长很长。'
        chunks = list(speech_chunks(text, 12))
        self.assertEqual(''.join(chunks), text)
        self.assertTrue(all(len(part) <= 12 for part in chunks))

    def test_public_menu_search_pagination_and_id_listing_do_not_switch_voice(self):
        self.setup_speech()
        public = Voice('c' * 32, '公开测试')
        self.client.public_voices.return_value = VoicePage((public,), 2, 10, True, True)
        plugin = Plugin()
        plugin.members = self.store
        plugin.on_message(self.message('/查看音色 温柔 2'), self.ctx)
        text = ''.join(row[1] for row in self.backend.sent)
        self.assertIn('中文公开音色（第 2 页）', text)
        self.assertIn(public.name, text)
        self.assertNotIn(public.id, text)
        self.assertIn('/查看音色 温柔 3', text)
        self.assertNotIn('个人音色：', text)
        self.client.public_voices.assert_called_once_with(page=2, keyword='温柔', page_size=10, all_languages=False)
        self.assertEqual(self.store.voice_selection(ROOM).voice_id, '')
        self.client.synthesize.assert_not_called()

    def test_menu_shows_ids_only_for_duplicate_or_truncated_names_and_preserves_all_language_paging(self):
        self.setup_speech()
        a, b, long = Voice('c' * 32, '重名'), Voice('d' * 32, '重名'), Voice('e' * 32, '很长' * 30)
        self.client.public_voices.return_value = VoicePage((a, b, long), 1, 10, True)
        plugin = Plugin()
        plugin.members = self.store
        plugin.on_message(self.message('/查看音色 全部 温柔'), self.ctx)
        text = ''.join(row[1] for row in self.backend.sent)
        self.assertIn('全部公开音色', text)
        self.assertIn('/查看音色 全部 温柔 2', text)
        for voice in (a, b, long):
            self.assertIn(voice.id, text)
        self.client.public_voices.assert_called_once_with(page=1, keyword='温柔', page_size=10, all_languages=True)

    def test_workspace_exact_name_has_priority_over_public_names(self):
        self.setup_speech()
        self.speech.select(ROOM, FIRST.name)
        self.client.public_voices.assert_not_called()
        self.client.public_voice.assert_not_called()

    def test_public_name_selection_persists_and_synthesizes_correct_id(self):
        self.setup_speech()
        public = Voice('c' * 32, '公开测试')
        self.client.public_voices.return_value = VoicePage((public,), 1, 100, False)
        self.speech.select(ROOM, public.name)
        self.assertEqual(self.new_store().voice_selection(ROOM).voice_id, public.id)
        self.assertEqual(self.speech.selected(OTHER_ROOM)[1], FIRST)
        deliver_model_reply(self.ctx, self.message('问题'), '公开音色回答')
        self.client.synthesize.assert_called_once_with('公开音色回答', public.id)
        self.client.public_voice.assert_not_called()
        self.assertEqual(self.backend.sent, [(ROOM, 'voice')])

    def test_duplicate_public_names_across_pages_require_id_without_changing_selection(self):
        self.setup_speech()
        a, b = Voice('c' * 32, '重名'), Voice('d' * 32, '重名')
        self.client.public_voices.side_effect = [VoicePage((a,), 1, 100, True), VoicePage((b,), 2, 100, False)]
        before = self.store.voice_selection(ROOM)
        with self.assertRaises(TTSError) as caught:
            self.speech.select(ROOM, '重名')
        self.assertIn(a.id, str(caught.exception))
        self.assertIn(b.id, str(caught.exception))
        self.assertEqual(self.store.voice_selection(ROOM), before)

    def test_public_id_outside_browsed_pages_is_loaded_once_and_works_after_restart(self):
        self.setup_speech()
        public = Voice('e' * 32, '未浏览的公开音色')
        self.client.public_voice.return_value = public
        self.speech.select(ROOM, public.id)
        self.assertEqual(self.speech.selected(ROOM)[1], public)
        self.client.public_voice.assert_called_once_with(public.id)
        with patch('wxbot_framework.speech.open_tts', return_value=self.client):
            self.speech.reload()
        self.assertEqual(self.speech.selected(ROOM)[1], public)
        self.assertEqual(self.client.public_voice.call_count, 2)

    def test_reload_during_public_fetch_cancels_stale_response(self):
        self.setup_speech()
        def fetch(**kwargs):
            with patch('wxbot_framework.speech.open_tts', return_value=self.client):
                self.speech.reload()
            return VoicePage((), 1, 10, False)
        self.client.public_voices.side_effect = fetch
        with self.assertRaises(SnapshotExpired):
            self.speech.public_catalog()


if __name__ == '__main__':
    unittest.main()
