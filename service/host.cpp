#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <sddl.h>

#include <algorithm>
#include <array>
#include <limits>
#include <memory>

#include "host.h"

namespace {

wchar_t serviceName[] = L"AmneziaLiveRoutes";
constexpr wchar_t pipeName[] = LR"(\\.\pipe\AmneziaLiveRoutes.v1)";
constexpr DWORD messageCapacity = 4096;
constexpr DWORD tickInterval = 2000;
constexpr DWORD requestTimeout = 5000;
constexpr DWORD commitTimeout = 15000;
constexpr DWORD replyTimeout = 5000;
constexpr DWORD ackTimeout = 1000;
constexpr DWORD cancelTimeout = 1000;
constexpr ULONGLONG noDeadline = std::numeric_limits<ULONGLONG>::max();

struct CloseHandleDeleter {
    void operator()(HANDLE handle) const { CloseHandle(handle); }
};
using Handle = std::unique_ptr<void, CloseHandleDeleter>;

struct LocalFreeDeleter {
    void operator()(void* pointer) const { LocalFree(pointer); }
};
using LocalMemory = std::unique_ptr<void, LocalFreeDeleter>;

std::wstring ownerSid;
HANDLE stopEvent = nullptr;  // Owned by wmain until the SCM dispatcher exits.
SERVICE_STATUS_HANDLE statusHandle = nullptr;

bool reportStatus(DWORD state, DWORD error = NO_ERROR)
{
    SERVICE_STATUS status{};
    status.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    status.dwCurrentState = state;
    status.dwWin32ExitCode = error;
    if (state == SERVICE_RUNNING) {
        status.dwControlsAccepted = SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN;
    } else if (state == SERVICE_START_PENDING || state == SERVICE_STOP_PENDING) {
        status.dwCheckPoint = 1;
        status.dwWaitHint = 5000;
    }
    return SetServiceStatus(statusHandle, &status) != FALSE;
}

DWORD WINAPI handleControl(DWORD control, DWORD, void*, void*)
{
    // Only the service main thread publishes transitions to the SCM.
    if (control == SERVICE_CONTROL_STOP || control == SERVICE_CONTROL_SHUTDOWN) {
        return SetEvent(stopEvent) ? NO_ERROR : GetLastError();
    }
    return control == SERVICE_CONTROL_INTERROGATE ? NO_ERROR : ERROR_CALL_NOT_IMPLEMENTED;
}

std::wstring clientImagePath()
{
    std::wstring path(32768, L'\0');
    const DWORD count = GetModuleFileNameW(nullptr, path.data(), static_cast<DWORD>(path.size()));
    if (!count || count >= path.size()) {
        return {};
    }
    path.resize(count);
    const auto separator = path.find_last_of(L'\\');
    if (separator == std::wstring::npos) {
        return {};
    }
    path.resize(separator + 1);
    path += L"AmneziaLive.exe";
    return path;
}

bool clientIsActive(HANDLE process)
{
    return WaitForSingleObject(process, 0) == WAIT_TIMEOUT;
}

Handle authenticateClient(HANDLE pipe, PSID expectedSid, const std::wstring& expectedImage)
{
    ULONG pid = 0;
    if (!GetNamedPipeClientProcessId(pipe, &pid) || !pid) {
        return {};
    }
    Handle process(OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, FALSE, pid));
    if (!process) {
        return {};
    }

    std::wstring image(32768, L'\0');
    DWORD imageLength = static_cast<DWORD>(image.size());
    if (!QueryFullProcessImageNameW(process.get(), 0, image.data(), &imageLength) ||
        CompareStringOrdinal(image.data(), static_cast<int>(imageLength),
                             expectedImage.c_str(), -1, TRUE) != CSTR_EQUAL) {
        return {};
    }

    HANDLE tokenHandle = nullptr;
    if (!OpenProcessToken(process.get(), TOKEN_QUERY, &tokenHandle)) {
        return {};
    }
    Handle token(tokenHandle);
    alignas(TOKEN_USER) BYTE buffer[sizeof(TOKEN_USER) + SECURITY_MAX_SID_SIZE]{};
    DWORD tokenLength = 0;
    if (!GetTokenInformation(token.get(), TokenUser, buffer, sizeof(buffer), &tokenLength) ||
        !EqualSid(reinterpret_cast<const TOKEN_USER*>(buffer)->User.Sid, expectedSid) ||
        !clientIsActive(process.get())) {
        return {};
    }
    return process;
}

struct PipeIo {
    Handle event{CreateEventW(nullptr, TRUE, FALSE, nullptr)};
    OVERLAPPED operation{};
    std::array<char, messageCapacity> buffer{};
    std::string reply;
    bool pending = false;

    void begin()
    {
        if (!ResetEvent(event.get())) {
            throw GetLastError();
        }
        operation = {};
        operation.hEvent = event.get();
    }
};

void tickIfDue(ULONGLONG& nextTick)
{
    if (GetTickCount64() >= nextTick) {
        onTick();
        nextTick = GetTickCount64() + tickInterval;
    }
}

DWORD waitForIo(HANDLE pipe, PipeIo& io, BOOL immediate, ULONGLONG deadline,
                ULONGLONG& nextTick, DWORD& transferred)
{
    if (!immediate) {
        const DWORD error = GetLastError();
        if (error != ERROR_IO_PENDING) {
            return error;
        }
        io.pending = true;
    }
    const HANDLE events[] = {stopEvent, io.event.get()};
    for (;;) {
        if (WaitForSingleObject(stopEvent, 0) == WAIT_OBJECT_0) {
            return ERROR_OPERATION_ABORTED;
        }
        const auto now = GetTickCount64();
        if (now >= deadline) {
            return ERROR_TIMEOUT;
        }
        if (now >= nextTick) {
            tickIfDue(nextTick);
            continue;
        }
        if (!immediate) {
            const auto waitFor = static_cast<DWORD>(std::min(deadline, nextTick) - now);
            const DWORD result = WaitForMultipleObjects(2, events, FALSE, waitFor);
            if (result == WAIT_OBJECT_0) {
                return ERROR_OPERATION_ABORTED;
            }
            if (result == WAIT_TIMEOUT) {
                continue;
            }
            if (result != WAIT_OBJECT_0 + 1) {
                throw GetLastError();
            }
            immediate = TRUE;
            continue;
        }
        if (GetOverlappedResult(pipe, &io.operation, &transferred, FALSE)) {
            io.pending = false;
            return NO_ERROR;
        }
        const DWORD error = GetLastError();
        io.pending = error == ERROR_IO_INCOMPLETE;
        return error;
    }
}

bool cancelPending(HANDLE pipe, PipeIo& io)
{
    if (!io.pending) {
        return true;
    }
    CancelIoEx(pipe, &io.operation);
    // A completion, including a failed/cancelled completion, releases the buffer.
    if (WaitForSingleObject(io.event.get(), cancelTimeout) != WAIT_OBJECT_0) {
        return false;
    }
    DWORD transferred = 0;
    return GetOverlappedResult(pipe, &io.operation, &transferred, FALSE) ||
           GetLastError() != ERROR_IO_INCOMPLETE;
}

void serveClient(HANDLE pipe, PipeIo& io, HANDLE process, ULONGLONG& nextTick)
{
    DWORD timeout = requestTimeout;
    for (int request = 0; request < 2; ++request) {
        DWORD size = 0;
        const auto readDeadline = GetTickCount64() + timeout;
        io.begin();
        const BOOL read = ReadFile(pipe, io.buffer.data(), messageCapacity, nullptr, &io.operation);
        if (waitForIo(pipe, io, read, readDeadline, nextTick, size) != NO_ERROR ||
            !size || !clientIsActive(process)) {
            return;
        }
        io.reply = processRequest(std::string(io.buffer.data(), size), ownerSid);
        if (io.reply.empty() || io.reply.size() > std::numeric_limits<DWORD>::max()) {
            return;
        }

        const auto replyDeadline = GetTickCount64() + replyTimeout;
        io.begin();
        const BOOL written = WriteFile(pipe, io.reply.data(), static_cast<DWORD>(io.reply.size()),
                                       nullptr, &io.operation);
        if (waitForIo(pipe, io, written, replyDeadline, nextTick, size) != NO_ERROR ||
            size != io.reply.size()) {
            return;
        }

        if (request == 0 && io.reply == "READY") {
            timeout = commitTimeout;
            continue;
        }

        // The one-byte acknowledgement proves the client could read the reply
        // before DisconnectNamedPipe discards unread data. Never dispatch it.
        const auto ackDeadline = GetTickCount64() + ackTimeout;
        io.begin();
        const BOOL acknowledged = ReadFile(pipe, io.buffer.data(), 1, nullptr, &io.operation);
        if (waitForIo(pipe, io, acknowledged, ackDeadline, nextTick, size) == NO_ERROR &&
            size == 1 && io.buffer[0] == 'X') {
            return;
        }
        return;
    }
}

DWORD serve(HANDLE pipe, PSID sid, const std::wstring& image, std::unique_ptr<PipeIo> io)
{
    auto nextTick = GetTickCount64() + tickInterval;
    while (WaitForSingleObject(stopEvent, 0) == WAIT_TIMEOUT) {
        DWORD error = NO_ERROR;
        try {
            tickIfDue(nextTick);
            io->begin();
            const BOOL connected = ConnectNamedPipe(pipe, &io->operation);
            DWORD transferred = 0;
            const DWORD result = waitForIo(pipe, *io, connected, noDeadline, nextTick, transferred);
            if (result == NO_ERROR || result == ERROR_PIPE_CONNECTED) {
                if (const auto client = authenticateClient(pipe, sid, image)) {
                    serveClient(pipe, *io, client.get(), nextTick);
                }
            } else if (result != ERROR_NO_DATA && result != ERROR_BROKEN_PIPE &&
                       result != ERROR_OPERATION_ABORTED) {
                error = result;
            }
        } catch (DWORD win32Error) {
            error = win32Error;
        } catch (...) {
            error = ERROR_GEN_FAILURE;
        }

        const bool drained = cancelPending(pipe, *io);
        DisconnectNamedPipe(pipe);
        try {
            onDisconnect();
        } catch (...) {
            error = ERROR_GEN_FAILURE;
        }
        if (!drained) {
            // Retain OVERLAPPED and its buffers until process exit if the
            // driver has not confirmed cancellation. This instance will stop.
            static_cast<void>(io.release());
            return ERROR_TIMEOUT;
        }
        io->pending = false;
        if (error != NO_ERROR) {
            return error;
        }
    }
    return NO_ERROR;
}

DWORD runService()
{
    PSID rawSid = nullptr;
    if (!ConvertStringSidToSidW(ownerSid.c_str(), &rawSid)) {
        return GetLastError();
    }
    const LocalMemory sid(rawSid);
    wchar_t* rawCanonical = nullptr;
    if (!IsValidSid(sid.get())) {
        return ERROR_INVALID_SID;
    }
    if (!ConvertSidToStringSidW(sid.get(), &rawCanonical)) {
        return GetLastError();
    }
    const LocalMemory canonical(rawCanonical);
    if (ownerSid != rawCanonical) {
        return ERROR_INVALID_SID;
    }

    const auto image = clientImagePath();
    if (image.empty()) {
        return ERROR_BAD_PATHNAME;
    }
    // 0x00100183 grants data read/write, attribute read/write and synchronize.
    // Generic write would also grant FILE_CREATE_PIPE_INSTANCE.
    const std::wstring sddl = L"O:SYD:P(D;;GA;;;NU)(A;;GA;;;SY)(A;;0x00100183;;;" +
                              ownerSid + L")S:(ML;;NW;;;ME)";
    PSECURITY_DESCRIPTOR rawDescriptor = nullptr;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.c_str(), SDDL_REVISION_1, &rawDescriptor, nullptr)) {
        return GetLastError();
    }
    const LocalMemory descriptor(rawDescriptor);
    SECURITY_ATTRIBUTES attributes{sizeof(attributes), descriptor.get(), FALSE};
    const HANDLE rawPipe = CreateNamedPipeW(
        pipeName, PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED | FILE_FLAG_FIRST_PIPE_INSTANCE,
        PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
        1, messageCapacity, messageCapacity, 0, &attributes);
    if (rawPipe == INVALID_HANDLE_VALUE) {
        return GetLastError();
    }
    Handle pipe(rawPipe);
    auto io = std::make_unique<PipeIo>();
    if (!io->event) {
        return GetLastError();
    }
    if (!reportStatus(SERVICE_RUNNING)) {
        return GetLastError();
    }

    const DWORD result = serve(pipe.get(), sid.get(), image, std::move(io));
    reportStatus(SERVICE_STOP_PENDING);
    pipe.reset();
    onShutdown();
    return result;
}

void WINAPI serviceMain(DWORD, wchar_t**)
{
    statusHandle = RegisterServiceCtrlHandlerExW(serviceName, handleControl, nullptr);
    if (!statusHandle || !reportStatus(SERVICE_START_PENDING)) {
        return;
    }
    DWORD error = NO_ERROR;
    try {
        error = runService();
    } catch (...) {
        error = ERROR_GEN_FAILURE;
    }
    reportStatus(SERVICE_STOPPED, error);
}

} // namespace

int wmain(int argc, wchar_t** argv)
{
    if (argc != 2 || wcsncmp(argv[1], L"S-1-", 4) != 0) {
        return ERROR_INVALID_PARAMETER;
    }
    ownerSid = argv[1];
    Handle stop(CreateEventW(nullptr, TRUE, FALSE, nullptr));
    if (!stop) {
        return static_cast<int>(GetLastError());
    }
    stopEvent = stop.get();
    SERVICE_TABLE_ENTRYW table[] = {{serviceName, serviceMain}, {nullptr, nullptr}};
    return StartServiceCtrlDispatcherW(table) ? 0 : static_cast<int>(GetLastError());
}
