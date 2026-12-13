// Offline transaction simulator; never link with the live network/registry layer.
#include "../service/host.h"
#include "../service/routes.h"
#include "../service/registry.h"
#include <cassert>
#include <iostream>
#include <map>

const std::wstring user = L"test";
Link state{7, 2, 3, 0xc0a80101};
const uint32_t first = 0x01020304, second = 0x01020305;
const std::string before(32, 'a'), after(32, 'b');
Snapshot settings;
std::map<uint32_t, RouteKind> table;
int permits = 0;
uint32_t failCreate = 0;

bool readLink(Link& out) { out = state; return true; }
bool validAddress(uint32_t ip) { return ip == first || ip == second; }
bool protectedDns(uint32_t) { return false; }
bool readSettings(const std::wstring& sid, Snapshot& out) {
    out = settings;
    return sid == user;
}
RouteKind inspect(uint32_t ip, const Link&) {
    return table.count(ip) ? table.at(ip) : RouteKind::Absent;
}
bool bestIs(uint32_t ip, DWORD index) {
    return index == (table.count(ip) ? state.physical : state.vpn);
}
bool createRoute(uint32_t ip, const Link&, bool native) {
    return ip != failCreate && table.emplace(ip, native ? RouteKind::Native : RouteKind::Leased).second;
}
bool renewRoute(uint32_t, const Link&) { return true; }
bool deleteRoute(uint32_t ip, const Link& link, RouteKind expected) {
    return inspect(ip, link) == expected && table.erase(ip) == 1;
}
HANDLE openPermit(uint32_t, const Link&) {
    ++permits;
    return reinterpret_cast<HANDLE>(1);
}
bool closePermit(HANDLE) { --permits; return true; }

std::string message(bool add, bool two = false) {
    std::string msg = "ALR1";
    for (auto x : {state.tunnel, state.vpn, state.physical, static_cast<DWORD>(state.gateway)})
        msg.append(reinterpret_cast<const char*>(&x), 4);
    uint16_t counts[2]{};
    counts[add ? 0 : 1] = two ? 2 : 1;
    msg.append(reinterpret_cast<const char*>(counts), 4);
    msg += add ? before + after : after + before;
    msg += "\x01\x02\x03\x04";
    if (two) msg += "\x01\x02\x03\x05";
    return msg;
}

int main() {
    settings = {{}, before, "profile"};
    auto send = [](const std::string& msg) { return processRequest(msg, user); };
    assert(send("PING") == "OK");
    assert(processRequest("PING", L"other") == "DENIED");
    const auto add = message(true);
    for (size_t i = 0; i < add.size(); ++i)
        assert(send(add.substr(0, i)) == "REJECTED");
    auto invalid = add;
    invalid[4]++;
    assert(send(invalid) == "REJECTED");
    invalid = add;
    invalid[24]++;
    assert(send(invalid) == "REJECTED");
    invalid = add;
    invalid.back() = 0;
    assert(send(invalid) == "REJECTED");
    assert(send(message(false)) == "REJECTED");
    assert(send(add) == "READY");
    onDisconnect();
    assert(table.empty() && permits == 0);
    assert(send(add) == "READY" && send("COMMIT") == "REJECTED");
    assert(table.empty() && permits == 0);
    assert(send(add) == "READY" && send("ABORT") == "OK");
    failCreate = second;
    assert(send(message(true, true)) == "REJECTED");
    assert(table.empty() && permits == 0);
    failCreate = 0;
    assert(send(add) == "READY");
    settings = {{first}, after, "profile"};
    assert(send("COMMIT") == "OK");
    onDisconnect();
    onTick();
    assert(permits == 1 && table.at(first) == RouteKind::Leased);
    assert(send(message(false)) == "READY");
    onDisconnect();
    assert(permits == 1 && table.at(first) == RouteKind::Leased);
    assert(send(message(false)) == "READY");
    settings = {{}, before, "profile"};
    assert(send("COMMIT") == "OK");
    assert(table.empty() && permits == 0);
    assert(send(add) == "READY");
    settings = {{first}, after, "profile"};
    assert(send("COMMIT") == "OK");
    state.tunnel++;
    onTick();
    assert(table.empty() && permits == 0);
    table[first] = RouteKind::Native;
    assert(send(message(false)) == "READY");
    onDisconnect();
    assert(table.at(first) == RouteKind::Native && permits == 0);
    onShutdown();
    assert(table.at(first) == RouteKind::Native);
    std::cout << "Service transaction and rollback checks passed.\n";
}
