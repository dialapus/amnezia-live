// Build this test as one translation unit to exercise the private parser.
#include "../service/registry.cpp"

#include <cstdlib>
#include <iostream>

namespace {

using Bytes = std::vector<BYTE>;

void check(bool condition, const char* test)
{
    if (!condition) {
        std::cerr << test << " failed\n";
        std::exit(1);
    }
}

void number(Bytes& payload, uint32_t value)
{
    for (int shift = 24; shift >= 0; shift -= 8)
        payload.push_back(static_cast<BYTE>(value >> shift));
}

void qstring(Bytes& payload, std::wstring_view value)
{
    number(payload, static_cast<uint32_t>(value.size() * 2));
    for (auto unit : value) {
        payload.push_back(static_cast<BYTE>(unit >> 8));
        payload.push_back(static_cast<BYTE>(unit));
    }
}

Bytes map(uint32_t count)
{
    Bytes payload;
    number(payload, 8);
    number(payload, count);
    return payload;
}

void entry(Bytes& payload, std::wstring_view name, std::wstring_view value)
{
    qstring(payload, name);
    number(payload, 10);
    qstring(payload, value);
}

Bytes envelope(const Bytes& payload)
{
    Bytes raw;
    for (auto ch : std::string_view("@Variant("))
        raw.insert(raw.end(), {static_cast<BYTE>(ch), 0});
    for (auto ch : payload)
        raw.insert(raw.end(), {ch, 0});
    raw.insert(raw.end(), {')', 0});
    return raw;
}

bool valid(const Bytes& raw)
{
    std::set<uint32_t> ips;
    return decodeSites(raw, ips);
}

void parserTests()
{
    std::set<uint32_t> ips;
    check(decodeSites(envelope(map(0)), ips) && ips.empty(), "empty map");
    auto payload = map(7);
    entry(payload, L"10.0.0.0/8", L"text");
    entry(payload, L"192.0.2.0/0.0.0.255", L"");
    entry(payload, L"192.0.2.1", L"");
    entry(payload, L"192.0.2.99/32", L"");
    entry(payload, L"example.test", L"198.51.100.2");
    qstring(payload, L"\U0001f680.test");
    number(payload, 11);
    number(payload, 3);
    qstring(payload, L"198.51.100.2");
    qstring(payload, L"203.0.113.3");
    qstring(payload, L"");
    entry(payload, L"\ue000.test", L"");
    const auto raw = envelope(payload);
    check(decodeSites(raw, ips) && ips == std::set<uint32_t>{0xc0000201, 0xc6336402, 0xcb007103},
          "QString/QStringList, UTF-16 order, CIDR and deduplicated host-order IPv4");
    for (size_t size = 0; size < raw.size(); ++size)
        check(!valid(Bytes(raw.begin(), raw.begin() + size)), "truncation");
    auto invalid = raw;
    invalid[19] = 1;
    check(!valid(invalid), "non-Latin-1 payload");
    invalid = raw;
    invalid.resize(maxValueBytes + 2);
    check(!valid(invalid), "excessive binary length");
    check(!valid(envelope(map(0xffffffff))), "excessive map count");
    auto trailing = map(0);
    number(trailing, 0);
    check(!valid(envelope(trailing)), "trailing payload");

    for (const auto kind : {9u, 10u, 11u}) {
        payload = map(1);
        qstring(payload, L"example.test");
        number(payload, kind);
        number(payload, kind == 9 ? 0 : 0xffffffff);
        check(!valid(envelope(payload)), "invalid Qt type, null string or excessive list count");
    }
    for (const auto stringBytes : {Bytes{0x00}, Bytes{0xd8, 0x00}, Bytes{0xdc, 0x00}}) {
        payload = map(1);
        qstring(payload, L"example.test");
        number(payload, 10);
        number(payload, static_cast<uint32_t>(stringBytes.size()));
        payload.insert(payload.end(), stringBytes.begin(), stringBytes.end());
        check(!valid(envelope(payload)), "malformed UTF-16 string");
    }
    payload = map(2);
    entry(payload, L"b.test", L"");
    entry(payload, L"b.test", L"");
    check(!valid(envelope(payload)), "duplicate key");
    payload = map(2);
    entry(payload, L"b.test", L"");
    entry(payload, L"a.test", L"");
    check(!valid(envelope(payload)), "noncanonical key order");

    for (const auto ip : {L"1.2.3", L"1.2.3.04", L"1.2.3.256", L"1.2..3", L"1.2.3.4.5"}) {
        payload = map(1);
        entry(payload, L"example.test", ip);
        check(!valid(envelope(payload)), "malformed IPv4 value");
        payload = map(1);
        entry(payload, ip, L"");
        check(!valid(envelope(payload)), "malformed IPv4 key");
    }
    for (const auto cidr : {L"192.0.2.1/24", L"192.0.2.0/33", L"192.0.2.0/255.0.255.0"}) {
        payload = map(1);
        entry(payload, cidr, L"");
        check(!valid(envelope(payload)), "malformed CIDR key");
    }
    Snapshot missing;
    check(!readSettings(L"S-1-0-0", missing), "missing user hive");
    std::cout << "Synthetic registry parser checks passed\n";
}

std::string hexDigest(const std::string& bytes)
{
    static constexpr char digits[] = "0123456789abcdef";
    std::string hex;
    for (const unsigned char byte : bytes) {
        hex.push_back(digits[byte >> 4]);
        hex.push_back(digits[byte & 0x0f]);
    }
    return hex;
}

void liveComparison(const wchar_t* sid)
{
    Snapshot snapshot;
    check(readSettings(sid, snapshot), "live settings");
    std::string digest;
    std::string profile;
    size_t count = 0;
    check(static_cast<bool>(std::cin >> digest >> profile >> count), "Python comparison input");
    check(snapshot.digest.size() == 32 && hexDigest(snapshot.digest) == digest, "ExceptSites digest");
    check(snapshot.profile.size() == 32 && hexDigest(snapshot.profile) == profile, "profile digest");
    check(snapshot.ips.size() == count, "IPv4 count");
    for (const auto address : snapshot.ips) {
        uint32_t expected = 0;
        check(static_cast<bool>(std::cin >> expected) && address == expected, "host-order IPv4 match");
    }
    std::cout << "Live Python comparison matched both digests and " << count << " IPv4 addresses\n";
}

}  // namespace

int wmain(int argc, wchar_t** argv)
{
    check(argc == 1 || argc == 2, "argument count");
    parserTests();
    if (argc == 2)
        liveComparison(argv[1]);
}
