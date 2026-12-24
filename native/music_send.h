#pragma once

// 微信 4.2.0.12。复用文本消息对象：appmsg XML 以 UTF-16 写入 +0x120，类型写成 49/3。
struct MusicConfig {
    TextConfig base;
    char account[128];
    char xml[16000];
    uint32_t send;
    uint32_t reserved;
};
static_assert(sizeof(MusicConfig) == 17824, "Unexpected music config ABI");
static_assert(offsetof(MusicConfig, account) == 1688, "Unexpected music account offset");
static_assert(offsetof(MusicConfig, xml) == 1816, "Unexpected music xml offset");
static_assert(offsetof(MusicConfig, send) == 17816, "Unexpected music mode offset");

static constexpr uint64_t native_music_type = (3ull << 32) | 49;
static constexpr uint32_t native_music_subtype = 3;
static volatile LONG music_admission = 0;

struct MusicTaskLease {
    MusicConfig config;
    explicit MusicTaskLease(const MusicConfig& value) : config(value) {
        _InterlockedIncrement(&live_tasks);
    }
    ~MusicTaskLease() { _InterlockedDecrement(&live_tasks); }
};

static bool music_xml_ready(const char* xml, size_t length) {
    if (!xml || length < 32 || length >= sizeof(MusicConfig::xml)) return false;
    if (std::strncmp(xml, "<appmsg", 7) || !std::strstr(xml, "<type>3</type>") ||
            !std::strstr(xml, "wx8dd6ecd81906fd84") || !std::strstr(xml, "</appmsg>"))
        return false;
    for (size_t index = 0; index < length; ++index) {
        const unsigned char ch = static_cast<unsigned char>(xml[index]);
        if (ch < 32 && ch != '\t' && ch != '\n' && ch != '\r') return false;
    }
    return true;
}

static bool set_music_wide_xml(unsigned char* object, const char* xml) {
    wchar_t wide[16128]{};
    const int chars = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, xml, -1, wide, 16128);
    if (chars <= 1) return false;
    FileWideString view{};
    view.length = static_cast<uint64_t>(chars - 1);
    if (view.length < 8) {
        std::memcpy(view.data, wide, static_cast<size_t>(chars) * sizeof(wchar_t));
        view.capacity = 7;
    } else {
        *reinterpret_cast<wchar_t**>(view.data) = wide;
        view.capacity = view.length;
    }
    using CopyWide = void* (__fastcall*)(void*, const FileWideString*);
    reinterpret_cast<CopyWide>(core_address(core_base, 0x9b5d0))(object + 0x120, &view);
    return true;
}

static bool set_music_string(SmallString* string, const char* text) {
    const size_t length = std::strlen(text);
    if (!length || length >= 16000 || string->capacity != 15 || string->length != 0) return false;
    if (length < 16) return set_inline(string, text);
    using Allocate = void* (__fastcall*)(size_t);
    const auto allocate = reinterpret_cast<Allocate>(core_address(core_base, 0x74ab89c));
    // WeChat 字符串在 capacity+1 >= 4096 时走 32 字节对齐分配，释放时从指针前 8 字节取回原块。
    const size_t capacity = length | 0xf;
    char* data = nullptr;
    if (capacity + 1 >= 4096) {
        char* raw = static_cast<char*>(allocate(capacity + 0x28));
        if (!raw) return false;
        data = reinterpret_cast<char*>((reinterpret_cast<uintptr_t>(raw) + 0x27) & ~uintptr_t(0x1f));
        *reinterpret_cast<char**>(data - 8) = raw;
    } else {
        data = static_cast<char*>(allocate(capacity + 1));
        if (!data) return false;
    }
    std::memcpy(data, text, length + 1);
    std::memcpy(string->data, &data, sizeof(data));
    string->length = length;
    string->capacity = capacity;
    return true;
}

static void music_copy_error(const unsigned char* result, char* output, size_t size) {
    if (!output || !size) return;
    output[0] = 0;
    __try {
        const auto error = reinterpret_cast<const SmallString*>(result + 8);
        if (!error->length || error->length >= size || error->capacity < error->length) return;
        const char* bytes = error->capacity > 15 ?
            *reinterpret_cast<const char* const*>(error->data) : error->data;
        if (!bytes) return;
        std::memcpy(output, bytes, static_cast<size_t>(error->length));
        output[error->length] = 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        output[0] = 0;
    }
}

static void music_write_report(const MusicTaskLease& lease, const TestResult& report,
                               DWORD status, bool sent, const char* native_error) {
    FILE* log = nullptr;
    const auto& config = lease.config;
    if (_wfopen_s(&log, config.base.base.log_path, L"wb") != 0 || !log) return;
    const bool success = status == ERROR_SUCCESS && !report.exception &&
        !report.native_status && !report.native_status_high;
    std::fprintf(log, "{\"operation\":\"%s\",\"message_type\":49,\"app_type\":3,\"sent\":%s,"
        "\"stage\":%lu,\"exception\":%lu,\"exception_rva\":\"0x%llx\",\"status\":%lu,\"native_status\":%u,"
        "\"native_status_high\":%u,\"xml_bytes\":%llu,\"completion_success\":%s,\"target\":",
        config.send ? "music_send" : "music_probe", sent ? "true" : "false", report.stage,
        report.exception, static_cast<unsigned long long>(report.exception_pc ? report.exception_pc - core_base : 0),
        status, report.native_status, report.native_status_high,
        static_cast<unsigned long long>(std::strlen(config.xml)), success ? "true" : "false");
    write_json_string(log, config.base.target);
    std::fputs(",\"text\":", log);
    write_json_string(log, config.base.base.text);
    std::fputs(",\"native_error\":", log);
    write_json_string(log, native_error ? native_error : "");
    std::fputs("}\n", log);
    std::fclose(log);
}

static void music_on_task(const MusicTaskLease& lease) {
    const MusicConfig& config = lease.config;
    SharedMessage context{}, provider{}, manager{}, message{};
    alignas(16) unsigned char result[128]{};
    char native_error[1024]{};
    char wire[16128]{};
    TestResult report{};
    report.native_status = 0xffffffffu;
    DWORD status = ERROR_GEN_FAILURE;
    bool sent = false;
    _InterlockedIncrement(&active_callbacks);
    __try {
        __try {
            report.stage = 90;
            using GetContext = SharedMessage* (__fastcall*)(SharedMessage*);
            using GetService = SharedMessage* (__fastcall*)(void*, SharedMessage*);
            using Factory = SharedMessage* (__fastcall*)(SharedMessage*);
            reinterpret_cast<GetContext>(core_address(core_base, 0x47220))(&context);
            if (!emoticon_account_matches(context, config.account)) {
                status = ERROR_NOT_READY;
                __leave;
            }
            report.stage = 91;
            reinterpret_cast<Factory>(core_address(core_base, 0x6f4c70))(&message);
            if (!message.object || !message.control ||
                    *static_cast<const uintptr_t*>(message.object) != core_address(core_base, 0x8e53588)) {
                status = ERROR_INVALID_DATA;
                __leave;
            }
            auto object = static_cast<unsigned char*>(message.object);
            if (strcpy_s(wire, config.xml) || strcat_s(wire, "<fromusername>") ||
                    strcat_s(wire, config.account) || strcat_s(wire, "</fromusername>")) {
                status = ERROR_INVALID_DATA;
                __leave;
            }
            if (!set_native_string(reinterpret_cast<SmallString*>(object + 0xb0), config.base.target) ||
                    !set_music_string(reinterpret_cast<SmallString*>(object + 0x758), wire) ||
                    !set_music_wide_xml(object, wire)) {
                status = ERROR_NOT_ENOUGH_MEMORY;
                __leave;
            }
            *reinterpret_cast<uint64_t*>(object + 0x118) = native_music_type;
            *reinterpret_cast<uint64_t*>(object + 0x1c8) = std::strlen(wire);
            if (*reinterpret_cast<const uint64_t*>(object + 0x118) != native_music_type ||
                    !emoticon_account_matches(context, config.account)) {
                status = ERROR_INVALID_DATA;
                __leave;
            }
            if (!config.send) {
                report.stage = 92;
                report.native_status = 0;
                status = ERROR_SUCCESS;
                __leave;
            }
            report.stage = 93;
            reinterpret_cast<GetService>(core_address(core_base, 0x36c740))(context.object, &provider);
            if (!provider.object || !provider.control) { status = ERROR_NOT_READY; __leave; }
            reinterpret_cast<GetService>(core_address(core_base, 0x6f4d90))(provider.object, &manager);
            if (!manager.object || !manager.control || !emoticon_account_matches(context, config.account)) {
                status = ERROR_NOT_READY;
                __leave;
            }
            SharedMessage transferred = message;
            _InterlockedIncrement(reinterpret_cast<volatile LONG*>(
                static_cast<unsigned char*>(message.control) + 8));
            reinterpret_cast<SendFunction>(core_address(core_base, 0x178f100))(manager.object, result, &transferred, 1);
            transferred = {};
            report.native_status = *reinterpret_cast<const uint32_t*>(result);
            report.native_status_high = *reinterpret_cast<const uint32_t*>(result + 4);
            music_copy_error(result, native_error, sizeof(native_error));
            sent = !report.native_status && !report.native_status_high;
            report.stage = 94;
            status = sent ? ERROR_SUCCESS : ERROR_GEN_FAILURE;
        } __except (record_exception(GetExceptionInformation(), &report)) {
            status = ERROR_GEN_FAILURE;
        }
        guarded_release_shared(reinterpret_cast<SharedMessage*>(result + 40), &report);
        image_free_string(reinterpret_cast<SmallString*>(result + 8), &report);
        guarded_release_shared(&message, &report);
        guarded_release_shared(&manager, &report);
        guarded_release_shared(&provider, &report);
        guarded_release_shared(&context, &report);
        music_write_report(lease, report, status, sent, native_error);
    } __finally { _InterlockedDecrement(&active_callbacks); }
}

static DWORD music_copy_config(void* parameter, MusicConfig* config) {
    if (!parameter) return ERROR_INVALID_PARAMETER;
    __try { *config = *static_cast<const MusicConfig*>(parameter); }
    __except (EXCEPTION_EXECUTE_HANDLER) { return ERROR_INVALID_PARAMETER; }
    return ERROR_SUCCESS;
}

static DWORD music_dispatch(void* parameter, bool send) {
    if (live_tasks || live_completions) return ERROR_BUSY;
    MusicConfig config{};
    DWORD status = music_copy_config(parameter, &config);
    if (status) return status;
    const size_t title_length = strnlen_s(config.base.base.text, sizeof(config.base.base.text));
    const size_t xml_length = strnlen_s(config.xml, sizeof(config.xml));
    const size_t target_length = strnlen_s(config.base.target, sizeof(config.base.target));
    const size_t account_length = strnlen_s(config.account, sizeof(config.account));
    const size_t log_length = wcsnlen_s(config.base.base.log_path, std::size(config.base.base.log_path));
    if (config.base.base.size != sizeof(config) || config.base.base.pid != GetCurrentProcessId() ||
            config.send != (send ? 1u : 0u) || config.reserved ||
            !title_length || title_length >= sizeof(config.base.base.text) ||
            !music_xml_ready(config.xml, xml_length) ||
            !target_length || target_length >= sizeof(config.base.target) ||
            !account_length || account_length >= sizeof(config.account) ||
            !log_length || log_length >= std::size(config.base.base.log_path) ||
            !valid_target(config.base.target) || !valid_target(config.account) ||
            !std::strncmp(config.account, "gh_", 3) || std::strchr(config.account, '@') ||
            !std::strcmp(config.account, "filehelper"))
        return ERROR_INVALID_PARAMETER;
    HMODULE core = GetModuleHandleW(L"Weixin.dll");
    if (!core || !core_fingerprint(core) || core_profile_id != 4) return ERROR_NOT_SUPPORTED;
    core_base = reinterpret_cast<uintptr_t>(core);
    try {
        auto lease = std::make_shared<MusicTaskLease>(config);
        std::function<void()> task = [lease]() { music_on_task(*lease); };
        return schedule_task(config.base.base, &task);
    } catch (const std::bad_alloc&) { return ERROR_NOT_ENOUGH_MEMORY; }
    catch (...) { return ERROR_GEN_FAILURE; }
}

static DWORD music_export(void* parameter, bool send) {
    _InterlockedIncrement(&active_callbacks);
    bool admitted = false;
    __try {
        if (_InterlockedCompareExchange(&music_admission, 1, 0) != 0) return ERROR_BUSY;
        admitted = true;
        return music_dispatch(parameter, send);
    } __finally {
        if (admitted) _InterlockedExchange(&music_admission, 0);
        _InterlockedDecrement(&active_callbacks);
    }
}

extern "C" __declspec(dllexport) DWORD WINAPI WxInspectMusic(void* parameter) {
    return music_export(parameter, false);
}
extern "C" __declspec(dllexport) DWORD WINAPI WxSendMusic(void* parameter) {
    return music_export(parameter, true);
}
