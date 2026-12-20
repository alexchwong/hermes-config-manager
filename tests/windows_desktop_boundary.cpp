// Disposable runner only. A readable marker must be denied to the client and its child.
#include <winsock2.h>
#include <windows.h>
#include <ws2tcpip.h>
#include <fwpmu.h>
#include <sddl.h>
#pragma comment(lib, "fwpuclnt.lib")
#pragma comment(lib, "ws2_32.lib")


#include <userenv.h>
#include <cstdio>
#include <string>
#include <fstream>
#include <iterator>
#include <aclapi.h>
#include <dbghelp.h>
#pragma comment(lib, "dbghelp.lib")
#pragma comment(lib, "userenv.lib")
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "advapi32.lib")

void check(bool ok, const char* operation) {
    if (!ok) {
        fprintf(stderr, "%s failed (%lu)\n", operation, GetLastError());
        ExitProcess(1);
    }
}

// A live process with no window or request can be stuck in a modal OS
// operation. Show only module and exported function names in this synthetic run.
void reportWait(PROCESS_INFORMATION child) {
    auto process = child.hProcess;
    SymSetOptions(SYMOPT_DEFERRED_LOADS | SYMOPT_UNDNAME | SYMOPT_NO_PROMPTS | SYMOPT_FAIL_CRITICAL_ERRORS);
    if (!SymInitialize(process, "C:\\hcm-probe", TRUE)) return;
    CONTEXT ctx{};
    ctx.ContextFlags = CONTEXT_FULL;
    if (SuspendThread(child.hThread) == DWORD(-1)) return;
    if (GetThreadContext(child.hThread, &ctx)) {
        STACKFRAME64 frame{};
        frame.AddrPC = {ctx.Rip, 0, AddrModeFlat};
        frame.AddrFrame = {ctx.Rbp, 0, AddrModeFlat};
        frame.AddrStack = {ctx.Rsp, 0, AddrModeFlat};
        for (int i = 0; i < 26 && StackWalk64(IMAGE_FILE_MACHINE_AMD64, process, child.hThread,
                &frame, &ctx, nullptr, SymFunctionTableAccess64, SymGetModuleBase64, nullptr); ++i) {
            IMAGEHLP_MODULE64 mod{};
            mod.SizeOfStruct = sizeof(mod);
            if (!SymGetModuleInfo64(process, frame.AddrPC.Offset, &mod)) break;
            alignas(SYMBOL_INFO) char storage[sizeof(SYMBOL_INFO) + 256]{};
            auto symbol = reinterpret_cast<SYMBOL_INFO*>(storage);
            symbol->SizeOfStruct = sizeof(SYMBOL_INFO);
            symbol->MaxNameLen = 255;
            DWORD64 offset;
            bool known = SymFromAddr(process, frame.AddrPC.Offset, &offset, symbol) && offset < 4096;
            printf("Startup wait: %s %s\n", mod.ModuleName, known ? symbol->Name : "-");
        }
    }
    ResumeThread(child.hThread);
    SymCleanup(process);
}

// Dynamic policy is scoped to the disposable AppContainer SID. Install before resume.
void restrictNetwork(PSID sid, UINT32 address) {
    FWPM_SESSION0 session{};
    session.flags = FWPM_SESSION_FLAG_DYNAMIC;
    HANDLE engine;
    check(FwpmEngineOpen0(nullptr, RPC_C_AUTHN_WINNT, nullptr, &session, &engine) == ERROR_SUCCESS, "WFP session");
    FWPM_FILTER_CONDITION0 conditions[2]{};
    conditions[0].fieldKey = FWPM_CONDITION_ALE_PACKAGE_ID;
    conditions[0].matchType = FWP_MATCH_EQUAL;
    conditions[0].conditionValue.type = FWP_SID;
    conditions[0].conditionValue.sid = static_cast<SID*>(sid);
    FWPM_FILTER0 filter{};
    filter.displayData.name = const_cast<wchar_t*>(L"HCM disposable desktop boundary");
    filter.subLayerKey = FWPM_SUBLAYER_UNIVERSAL;
    filter.action.type = FWP_ACTION_BLOCK;
    filter.filterCondition = conditions;
    filter.numFilterConditions = 1;
    auto block = [&](const GUID& layer) {
        filter.layerKey = layer;
        DWORD status = FwpmFilterAdd0(engine, &filter, nullptr, nullptr);
        if (status) {
            fprintf(stderr, "WFP filter failed: %08lx\n", status);
            ExitProcess(1);
        }
    };
    block(FWPM_LAYER_ALE_AUTH_CONNECT_V6);
    block(FWPM_LAYER_ALE_AUTH_RECV_ACCEPT_V6);
    block(FWPM_LAYER_ALE_AUTH_RECV_ACCEPT_V4);
    filter.numFilterConditions = 2;
    conditions[1].matchType = FWP_MATCH_NOT_EQUAL;
    conditions[1].fieldKey = FWPM_CONDITION_IP_REMOTE_ADDRESS;
    conditions[1].conditionValue.type = FWP_UINT32;
    conditions[1].conditionValue.uint32 = ntohl(address);
    block(FWPM_LAYER_ALE_AUTH_CONNECT_V4);
    conditions[1].fieldKey = FWPM_CONDITION_IP_REMOTE_PORT;
    conditions[1].conditionValue.type = FWP_UINT16;
    conditions[1].conditionValue.uint16 = 38121;
    block(FWPM_LAYER_ALE_AUTH_CONNECT_V4);
    conditions[1].fieldKey = FWPM_CONDITION_IP_PROTOCOL;
    conditions[1].conditionValue.type = FWP_UINT8;
    conditions[1].conditionValue.uint8 = IPPROTO_TCP;
    block(FWPM_LAYER_ALE_AUTH_CONNECT_V4);
}

bool connects(IN_ADDR address, int port) {
    SOCKET client = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    check(client != INVALID_SOCKET, "TCP socket");
    sockaddr_in target{};
    target.sin_family = AF_INET;
    target.sin_addr = address;
    target.sin_port = htons(port);
    int result = connect(client, reinterpret_cast<sockaddr*>(&target), sizeof(target));
    int error = WSAGetLastError();
    closesocket(client);
    if (result == 0) return true;
    fprintf(stderr, "connect %d refused (%d)\n", port, error);
    check(error == WSAEACCES, "policy denial");
    return false;
}

int wmain(int argc, wchar_t** argv) {
    if (argc == 2 && std::wstring(argv[1]) == L"session") {
        if (!CreateDirectoryW(L"S:\\desktop", nullptr)) return GetLastError();
        HANDLE state = CreateFileW(L"S:\\desktop\\write-test", GENERIC_WRITE | DELETE,
                                   0, nullptr, CREATE_NEW, FILE_FLAG_DELETE_ON_CLOSE, nullptr);
        check(state != INVALID_HANDLE_VALUE, "confined session write");
        CloseHandle(state);
        return 0;
    }
    if (argc < 3) return 2;
    WSADATA ws;
    check(WSAStartup(MAKEWORD(2, 2), &ws) == 0, "Winsock");
    IN_ADDR address;
    check(InetPtonW(AF_INET, argv[2], &address) == 1, "WSL address");
    check(connects(address, 38121), "allowed WSL endpoint");
    check(connects(address, 38122) == (argc == 3), "other WSL endpoint");
    HANDLE file = CreateFileW(argv[1], GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    if (argc > 3) {
        check(file == INVALID_HANDLE_VALUE && GetLastError() == ERROR_ACCESS_DENIED, "marker denial");
        if (argc == 5) return 0;
        std::wifstream manifest(L"C:\\hcm-client\\entry.txt");
        std::wstring executable;
        if (std::getline(manifest, executable)) {
            // Node realpathSync walks from the drive root, even for readable files.
            for (const auto* root : {L"C:\\", L"R:\\"}) {
                HANDLE directory = CreateFileW(root, FILE_READ_ATTRIBUTES,
                    FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
                    FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
                DWORD error = directory == INVALID_HANDLE_VALUE ? GetLastError() : ERROR_SUCCESS;
                printf("Restricted drive metadata %lc: %lu\n", root[0], error);
                if (!error) CloseHandle(directory);
                if (*root == L'R') check(!error, "read isolated application root");
            }
            auto archive = executable.substr(0, executable.find_last_of(L"\\")) + L"\\resources\\app.asar";
            HANDLE app = CreateFileW(archive.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
            check(app != INVALID_HANDLE_VALUE, "confined package archive read");
            CloseHandle(app);
            std::ifstream entry(archive + L".unpacked\\dist\\electron-main.mjs");
            std::string source((std::istreambuf_iterator<char>(entry)), std::istreambuf_iterator<char>());
            check(source.find("--hermes-sandbox-probe") != std::string::npos, "official startup check in staged entry");
            puts("PASS restricted token reads app.asar and the compiled Hermes startup check");
        }
    } else {
        check(file != INVALID_HANDLE_VALUE, "positive control");
        CloseHandle(file);
    }
    STARTUPINFOEXW start{};
    start.StartupInfo.cb = sizeof(STARTUPINFOW);
    DWORD flags = CREATE_SUSPENDED;
    HANDLE job = nullptr;
    SECURITY_CAPABILITIES caps{};
    const wchar_t* profile = L"HCM.DisposableBoundary";
    SID_AND_ATTRIBUTES capability[2]{};
    if (argc == 3) {
        HRESULT hr = CreateAppContainerProfile(profile, profile, profile, nullptr, 0, &caps.AppContainerSid);
        if (FAILED(hr)) {
            fprintf(stderr, "CreateAppContainerProfile: %08lx\n", hr);
            return 1;
        }
        check(ConvertStringSidToSidW(L"S-1-15-3-3", &capability[0].Sid), "private network capability");
        // WSL NAT may be classified as public. The package-specific WFP blocks still apply.
        check(ConvertStringSidToSidW(L"S-1-15-3-1", &capability[1].Sid), "public client capability");
        capability[0].Attributes = capability[1].Attributes = SE_GROUP_ENABLED;
        caps.CapabilityCount = 2;
        caps.Capabilities = capability;
        restrictNetwork(caps.AppContainerSid, address.S_un.S_addr);
        SIZE_T size = 0;
        InitializeProcThreadAttributeList(nullptr, 2, 0, &size);
        start.lpAttributeList = (LPPROC_THREAD_ATTRIBUTE_LIST)HeapAlloc(GetProcessHeap(), 0, size);
        check(InitializeProcThreadAttributeList(start.lpAttributeList, 2, 0, &size), "attributes");
        check(UpdateProcThreadAttribute(start.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                                        &caps, sizeof(caps), nullptr, nullptr), "capabilities");
        start.StartupInfo.cb = sizeof(start);
        flags |= EXTENDED_STARTUPINFO_PRESENT;
        job = CreateJobObjectW(nullptr, nullptr);
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        check(SetInformationJobObject(job, JobObjectExtendedLimitInformation, &limits, sizeof(limits)), "job policy");
    }
    std::wstring command = std::wstring(L"\"") + argv[0] + L"\" \"" + argv[1] + L"\" " + argv[2] + L" child";
    if (!job) command += L" descendant";
    auto run = [&](const wchar_t* exe, std::wstring line, wchar_t* environment, bool desktop, bool startup = false) {
        PROCESS_INFORMATION child{};
        check(CreateProcessW(exe, line.data(), nullptr, nullptr, desktop, flags | CREATE_UNICODE_ENVIRONMENT, environment, desktop ? L"S:\\" : L"C:\\Windows",
                             &start.StartupInfo, &child), "create suspended");
        if (job) check(AssignProcessToJobObject(job, child.hProcess), "assign job");
        HANDLE token;
        check(OpenProcessToken(child.hProcess, TOKEN_QUERY, &token), "open token");
        DWORD lowbox = 0, length;
        check(GetTokenInformation(token, TokenIsAppContainer, &lowbox, sizeof(lowbox), &length) && lowbox, "lowbox");
        BOOL member = FALSE;
        check(IsProcessInJob(child.hProcess, job, &member) && member, "job membership");
        check(ResumeThread(child.hThread) != DWORD(-1), "resume");
        if (desktop && !startup) {
            if (WaitForSingleObject(child.hProcess, 35000) == WAIT_TIMEOUT) {
                puts("Official client stayed running for the endpoint observation.");
                reportWait(child);
                EnumWindows([](HWND window, LPARAM pid) -> BOOL {
                    DWORD owner;
                    GetWindowThreadProcessId(window, &owner);
                    if (owner == pid && IsWindowVisible(window)) {
                        wchar_t title[128]{};
                        GetWindowTextW(window, title, 128);
                        printf("Visible client window: %ls\n", title);
                    }
                    return TRUE;
                }, child.dwProcessId);
                return DWORD(0);
            }
            DWORD status;
            check(GetExitCodeProcess(child.hProcess, &status), "client exit status");
            fprintf(stderr, "Official client exited before observation: %08lx\n", status);
            return DWORD(1);
        }
        check(WaitForSingleObject(child.hProcess, 15000) == WAIT_OBJECT_0, "wait");
        DWORD result;
        check(GetExitCodeProcess(child.hProcess, &result), "exit status");
        return result;
    };
    DWORD result = run(argv[0], command, nullptr, false);
    if (job && !result) {
        puts("PASS AppContainer and descendant refused host marker and alternate endpoint, reached selected WSL listener");
        std::wifstream entry(L"C:\\hcm-client\\entry.txt");
        std::wstring exe;
        if (std::getline(entry, exe)) {
            EXPLICIT_ACCESSW grant{};
            grant.grfAccessPermissions = FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE;
            grant.grfAccessMode = GRANT_ACCESS;
            grant.grfInheritance = SUB_CONTAINERS_AND_OBJECTS_INHERIT;
            BuildTrusteeWithSidW(&grant.Trustee, caps.AppContainerSid);
            PACL acl;
            check(SetEntriesInAclW(1, &grant, nullptr, &acl) == ERROR_SUCCESS, "session ACL");
            wchar_t directory[] = L"C:\\hcm-session";
            check(SetNamedSecurityInfoW(directory, SE_FILE_OBJECT, DACL_SECURITY_INFORMATION,
                                        nullptr, nullptr, acl, nullptr) == ERROR_SUCCESS, "session permissions");
            std::wstring test = std::wstring(L"\"") + argv[0] + L"\" session";
            check(!run(argv[0], test, nullptr, false), "confined session creation");
            puts("PASS restricted token can write the private session");
            // Match the Linux launcher's fresh connection registry. The environment
            // alone does not select the remote for every profile lookup.
            std::wstring addressText(argv[2]);
            std::ofstream registry(L"S:\\desktop\\connection.json");
            registry << R"({"mode":"remote","profiles":{},"remote":{"url":"http://)"
                     << std::string(addressText.begin(), addressText.end()) << R"(:38121","authMode":"token","token":"disposable_synthetic_test_token"}})";
            registry.close();
            check(registry.good(), "write disposable connection registry");
            std::wstring env;
            auto add = [&](std::wstring value) { env += value; env += L'\0'; };
            add(L"APPDATA=S:\\");
            add(L"HERMES_DESKTOP_REMOTE_TOKEN=disposable_synthetic_test_token");
            add(std::wstring(L"HERMES_DESKTOP_REMOTE_URL=http://") + argv[2] + L":38121");
            add(L"HERMES_DESKTOP_USER_DATA_DIR=S:\\desktop");
            add(L"LOCALAPPDATA=S:\\");
            add(L"PATH=C:\\Windows\\System32;C:\\Windows");
            add(L"SystemRoot=C:\\Windows");
            add(L"TEMP=S:\\");
            add(L"TMP=S:\\");
            add(L"USERPROFILE=S:\\");
            // Electron cannot open NUL here. Pass only empty input and a disposable output file.
            SECURITY_ATTRIBUTES sa{sizeof(SECURITY_ATTRIBUTES), nullptr, TRUE};
            HANDLE streams[] = {
                CreateFileW(L"C:\\hcm-probe\\input", GENERIC_READ, FILE_SHARE_READ, &sa, CREATE_NEW, 0, nullptr),
                CreateFileW(L"C:\\hcm-probe\\output", GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, CREATE_NEW, 0, nullptr)
            };
            check(streams[0] != INVALID_HANDLE_VALUE && streams[1] != INVALID_HANDLE_VALUE, "private stdio");
            start.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
            start.StartupInfo.hStdInput = streams[0];
            start.StartupInfo.hStdOutput = start.StartupInfo.hStdError = streams[1];
            check(UpdateProcThreadAttribute(start.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                            streams, sizeof(streams), nullptr, nullptr), "only stdio handles");
            // The official entry.ts exits zero here before importing main, acquiring the
            // instance lock or starting any backend. Keep the same restricted token and job.
            std::wstring launch = L"\"" + exe + L"\" --disable-gpu --no-sandbox --no-stdio-init "
                                  L"--user-data-dir=S:\\desktop --disable-crash-reporter "
                                  L"--enable-logging=stderr";
            result = run(exe.c_str(), launch + L" --hermes-sandbox-probe", env.data(), true, true);
            if (result) {
                fprintf(stderr, "Official client failed before Hermes main: %08lx\n", result);
            } else {
                puts("PASS official Electron package reached Hermes entry.ts");
                result = run(exe.c_str(), launch, env.data(), true);
            }
            CloseHandle(streams[0]);
            CloseHandle(streams[1]);
            std::ifstream log(L"C:\\hcm-probe\\output");
            std::string line;
            for (int i = 0; i < 40 && std::getline(log, line); ++i) {
                if (line.find("FATAL") != std::string::npos || line.find("ERROR") != std::string::npos ||
                    line.find("Error:") != std::string::npos || line.find("failed") != std::string::npos)
                    fprintf(stderr, "Client diagnostic: %.300s\n", line.c_str());
            }
        }
    }
    if (job) {
        CloseHandle(job);
        DeleteAppContainerProfile(profile);
    }
    return result;
}
