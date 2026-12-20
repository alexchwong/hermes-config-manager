// Disposable runner only. A readable marker must be denied to the client and its child.
#include <windows.h>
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

int wmain(int argc, wchar_t** argv) {
    if (argc < 2) return 2;
    HANDLE file = CreateFileW(argv[1], GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, 0, nullptr);
    if (argc > 2) {
        check(file == INVALID_HANDLE_VALUE && GetLastError() == ERROR_ACCESS_DENIED, "marker denial");
        if (argc == 4) return 0;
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
    if (argc == 2) {
        HRESULT hr = CreateAppContainerProfile(profile, profile, profile, nullptr, 0, &caps.AppContainerSid);
        if (FAILED(hr)) {
            fprintf(stderr, "CreateAppContainerProfile: %08lx\n", hr);
            return 1;
        }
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
    std::wstring command = std::wstring(L"\"") + argv[0] + L"\" \"" + argv[1] + L"\" child";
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
        if (!result) puts("PASS AppContainer and descendant refused the readable host marker");
    }
    return result;
}
