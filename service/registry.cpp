#include "registry.h"

#include <windows.h>
#include <bcrypt.h>

#include <cstring>
#include <memory>
#include <new>
#include <string_view>
#include <type_traits>
#include <utility>
#include <vector>

namespace {

constexpr DWORD maxValueBytes = 1024 * 1024;
constexpr auto amneziaKey = L"\\Software\\AmneziaVPN.ORG\\AmneziaVPN\\";
using RegistryKey = std::unique_ptr<std::remove_pointer_t<HKEY>, decltype(&RegCloseKey)>;

RegistryKey openSettings(const std::wstring& path)
{
    HKEY key = nullptr;
    if (RegOpenKeyExW(HKEY_USERS, path.c_str(), 0, KEY_QUERY_VALUE, &key) != ERROR_SUCCESS)
        return RegistryKey(nullptr, RegCloseKey);
    return RegistryKey(key, RegCloseKey);
}

bool readValue(HKEY key, const wchar_t* name, DWORD type, std::vector<BYTE>& bytes)
{
    DWORD size = 0;
    DWORD found = 0;
    if (RegQueryValueExW(key, name, nullptr, &found, nullptr, &size) != ERROR_SUCCESS ||
        found != type || size == 0 || size > maxValueBytes)
        return false;
    bytes.resize(size);
    return RegQueryValueExW(key, name, nullptr, &found, bytes.data(), &size) == ERROR_SUCCESS &&
           found == type && size == bytes.size();
}

bool readString(HKEY key, const wchar_t* name, std::wstring& value)
{
    std::vector<BYTE> bytes;
    if (!readValue(key, name, REG_SZ, bytes) || bytes.size() % sizeof(wchar_t) != 0)
        return false;
    value.resize(bytes.size() / sizeof(wchar_t));
    std::memcpy(value.data(), bytes.data(), bytes.size());
    if (value.back() != L'\0')
        return false;
    value.pop_back();
    return !value.empty() && value.find(L'\0') == std::wstring::npos;
}

bool directSites(HKEY conf)
{
    DWORD mode = 0;
    DWORD size = sizeof(mode);
    DWORD type = 0;
    if (RegQueryValueExW(conf, L"routeMode", nullptr, &type,
                        reinterpret_cast<BYTE*>(&mode), &size) != ERROR_SUCCESS ||
        type != REG_DWORD || size != sizeof(mode) || mode != 2)
        return false;
    std::wstring enabled;
    return readString(conf, L"sitesSplitTunnelingEnabled", enabled) &&
           (enabled == L"1" || (enabled.size() == 4 &&
            CompareStringOrdinal(enabled.data(), 4, L"true", 4, TRUE) == CSTR_EQUAL));
}

bool sha256(BYTE* bytes, ULONG size, std::string& digest)
{
    constexpr ULONG hashBytes = 32;
    digest.resize(hashBytes);
    return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, bytes, size,
                      reinterpret_cast<BYTE*>(digest.data()), hashBytes) == 0;
}

bool hashProfile(HKEY servers, std::string& digest)
{
    std::wstring profile;
    if (!readString(servers, L"defaultServerId", profile))
        return false;
    const int chars = static_cast<int>(profile.size());
    const int size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, profile.data(),
                                         chars, nullptr, 0, nullptr, nullptr);
    if (size <= 0)
        return false;
    std::vector<BYTE> utf8(size);
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, profile.data(), chars,
                               reinterpret_cast<char*>(utf8.data()), size, nullptr, nullptr) == size &&
           sha256(utf8.data(), static_cast<ULONG>(utf8.size()), digest);
}

class SiteStream {
public:
    explicit SiteStream(const std::vector<BYTE>& bytes) : bytes_(bytes) {}

    bool number(uint32_t& value)
    {
        if (remaining() < 4)
            return false;
        value = 0;
        for (int i = 0; i < 4; ++i)
            value = (value << 8) | bytes_[offset_++];
        return true;
    }

    bool count(uint32_t& value, size_t itemBytes)
    {
        return number(value) && value <= remaining() / itemBytes;
    }

    bool string(std::wstring& value)
    {
        uint32_t size = 0;
        if (!number(size) || size % 2 != 0 || size > remaining())
            return false;
        value.clear();
        const size_t end = offset_ + size;
        bool needsLowSurrogate = false;
        while (offset_ < end) {
            const auto unit = static_cast<wchar_t>((bytes_[offset_] << 8) | bytes_[offset_ + 1]);
            offset_ += 2;
            const bool lowSurrogate = unit >= 0xdc00 && unit <= 0xdfff;
            if (needsLowSurrogate != lowSurrogate)
                return false;
            needsLowSurrogate = unit >= 0xd800 && unit <= 0xdbff;
            value.push_back(unit);
        }
        return !needsLowSurrogate;
    }

    size_t remaining() const { return bytes_.size() - offset_; }

private:
    const std::vector<BYTE>& bytes_;
    size_t offset_ = 0;
};

bool decimal(std::wstring_view text, uint32_t max, uint32_t& value)
{
    if (text.empty())
        return false;
    value = 0;
    for (const auto ch : text) {
        if (ch < L'0' || ch > L'9')
            return false;
        value = value * 10 + static_cast<uint32_t>(ch - L'0');
        if (value > max)
            return false;
    }
    return true;
}

bool parseIPv4(std::wstring_view text, uint32_t& result)
{
    uint32_t ip = 0;
    for (int octet = 0; octet < 4; ++octet) {
        const size_t dot = text.find(L'.');
        if ((dot == text.npos) != (octet == 3))
            return false;
        const auto part = text.substr(0, dot);
        uint32_t value = 0;
        if (part.size() > 3 || (part.size() > 1 && part.front() == L'0') || !decimal(part, 255, value))
            return false;
        ip = (ip << 8) | value;
        if (dot != text.npos)
            text.remove_prefix(dot + 1);
    }
    result = ip;
    return true;
}

bool validRange(std::wstring_view text, size_t slash)
{
    uint32_t network = 0;
    if (!parseIPv4(text.substr(0, slash), network))
        return false;
    const auto prefix = text.substr(slash + 1);
    uint32_t bits = 0;
    uint32_t hostMask = 0;
    if (decimal(prefix, 32, bits)) {
        hostMask = bits == 32 ? 0 : 0xffffffffu >> bits;
    } else {
        uint32_t mask = 0;
        if (!parseIPv4(prefix, mask))
            return false;
        hostMask = ~mask;
        if ((hostMask & (hostMask + 1)) != 0)
            hostMask = mask;  // IPv4Network also accepts a dotted host mask.
        if ((hostMask & (hostMask + 1)) != 0)
            return false;
    }
    return (network & hostMask) == 0;
}

bool addAddress(std::wstring_view address, std::set<uint32_t>& ips)
{
    uint32_t ip = 0;
    if (!parseIPv4(address, ip))
        return false;
    ips.insert(ip);
    return true;
}

bool readEntry(SiteStream& stream, const std::wstring& name, std::set<uint32_t>& ips)
{
    const auto slash = name.find(L'/');
    const bool range = slash != name.npos;
    const bool literal = !name.empty() && name.find_first_not_of(L"0123456789.") == name.npos;
    if ((range && !validRange(name, slash)) || (literal && !addAddress(name, ips)))
        return false;
    uint32_t type = 0;
    if (!stream.number(type) || (type != 10 && type != 11))  // QString or QStringList.
        return false;
    uint32_t count = 1;
    if (type == 11 && !stream.count(count, 4))
        return false;
    std::wstring value;
    for (uint32_t i = 0; i < count; ++i) {
        if (!stream.string(value) || (!range && !literal && !value.empty() && !addAddress(value, ips)))
            return false;
    }
    return true;
}

bool decodeSites(const std::vector<BYTE>& raw, std::set<uint32_t>& ips)
{
    constexpr std::string_view prefix = "@Variant(";
    const size_t envelopeBytes = 2 * (prefix.size() + 1);
    if (raw.size() < envelopeBytes || raw.size() > maxValueBytes || raw.size() % 2 != 0 ||
        raw[raw.size() - 2] != ')' || raw.back() != 0)
        return false;
    for (size_t i = 0; i < prefix.size(); ++i) {
        if (raw[2 * i] != prefix[i] || raw[2 * i + 1] != 0)
            return false;
    }
    std::vector<BYTE> payload;
    payload.reserve((raw.size() - envelopeBytes) / 2);
    for (size_t i = 2 * prefix.size(); i < raw.size() - 2; i += 2) {
        if (raw[i + 1] != 0)
            return false;
        payload.push_back(raw[i]);
    }
    SiteStream stream(payload);
    uint32_t type = 0;
    uint32_t count = 0;
    // QVariantMap. Each entry needs a key length, a value type and a length or count.
    if (!stream.number(type) || type != 8 || !stream.count(count, 12))
        return false;
    std::wstring previous;
    std::wstring name;
    for (uint32_t i = 0; i < count; ++i) {
        // A canonical map has strictly increasing UTF-16 keys, as in read_sites().
        if (!stream.string(name) || (i != 0 && name <= previous) || !readEntry(stream, name, ips))
            return false;
        previous.swap(name);
    }
    return stream.remaining() == 0;
}

}  // namespace

bool readSettings(const std::wstring& ownerSid, Snapshot& out)
{
    try {
        const auto path = ownerSid + amneziaKey;
        const auto conf = openSettings(path + L"Conf");
        if (!conf || !directSites(conf.get()))
            return false;
        const auto servers = openSettings(path + L"Servers");
        Snapshot result;
        std::vector<BYTE> raw;
        if (!servers || !hashProfile(servers.get(), result.profile) ||
            !readValue(conf.get(), L"ExceptSites", REG_BINARY, raw) ||
            !decodeSites(raw, result.ips) ||
            !sha256(raw.data(), static_cast<ULONG>(raw.size()), result.digest))
            return false;
        out = std::move(result);
        return true;
    } catch (const std::bad_alloc&) {
        return false;
    }
}
