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
#pragma comment(lib, "userenv.lib")
#pragma comment(lib, "advapi32.lib")

void check(bool ok, const char* operation) {
    if (!ok) {
        fprintf(stderr, "%s failed (%lu)\n", operation, GetLastError());
        ExitProcess(1);
    }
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
        InitializeProcThreadAttributeList(nullptr, 1, 0, &size);
        start.lpAttributeList = (LPPROC_THREAD_ATTRIBUTE_LIST)HeapAlloc(GetProcessHeap(), 0, size);
        check(InitializeProcThreadAttributeList(start.lpAttributeList, 1, 0, &size), "attributes");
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
    PROCESS_INFORMATION child{};
    check(CreateProcessW(argv[0], command.data(), nullptr, nullptr, FALSE, flags, nullptr, L"C:\\Windows",
                         &start.StartupInfo, &child), "create suspended");
    if (job) check(AssignProcessToJobObject(job, child.hProcess), "assign job");
    HANDLE token;
    check(OpenProcessToken(child.hProcess, TOKEN_QUERY, &token), "open token");
    DWORD lowbox = 0, length;
    check(GetTokenInformation(token, TokenIsAppContainer, &lowbox, sizeof(lowbox), &length) && lowbox, "lowbox");
    BOOL member = FALSE;
    check(IsProcessInJob(child.hProcess, job, &member) && member, "job membership");
    check(ResumeThread(child.hThread) != DWORD(-1), "resume");
    check(WaitForSingleObject(child.hProcess, 15000) == WAIT_OBJECT_0, "wait");
    DWORD result;
    check(GetExitCodeProcess(child.hProcess, &result), "exit status");
    if (job) {
        CloseHandle(job);
        DeleteAppContainerProfile(profile);
        if (!result) puts("PASS AppContainer and descendant refused host marker and alternate endpoint, reached selected WSL listener");
    }
    return result;
}
