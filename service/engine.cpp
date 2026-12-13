// One serialized transaction per local connection. No command, file path,
// hostname, firewall definition or adapter selection is accepted from a caller.
#include "host.h"
#include "routes.h"
#include "registry.h"

#include <cstring>
#include <map>
#include <optional>
#include <set>
#include <vector>

namespace {
using IP = uint32_t;
using Kind = RouteKind;
struct Lease {
    HANDLE permit;
    ULONGLONG renewed;
    ULONGLONG restoreDeadline = 0;
};
struct Pending {
    Link link{};
    std::string before, after, profile;
    std::set<IP> desired, additions;
    std::map<IP, Kind> removals;
    std::map<IP, Lease> staged;
    std::set<IP> created, deleted;
};
std::optional<Pending> pending;
std::map<IP, Lease> active;
std::vector<HANDLE> retiring;
Link bound{};
std::wstring owner;
std::string profile;

bool same(const Link& a, const Link& b) {
    return a.tunnel == b.tunnel && a.physical == b.physical &&
           a.vpn == b.vpn && a.gateway == b.gateway;
}

bool live(const Link& link) {
    Link now{};
    return readLink(now) && same(link, now);
}

void retire(HANDLE handle) {
    if (handle && !closePermit(handle))
        retiring.push_back(handle);
}

void retryClose() {
    for (auto it = retiring.begin(); it != retiring.end();) {
        if (closePermit(*it))
            it = retiring.erase(it);
        else
            ++it;
    }
}

bool rollback() {
    if (!pending)
        return true;
    auto& tx = *pending;
    bool ok = true;
    for (auto& item : tx.staged)
        retire(item.second.permit);
    for (IP ip : tx.created) {
        if (inspect(ip, tx.link) != Kind::Absent && !deleteRoute(ip, tx.link, Kind::Leased))
            ok = false;
    }
    Snapshot settings;
    if (!tx.deleted.empty()) {
        if (!live(tx.link) || !readSettings(owner, settings) || settings.profile != tx.profile ||
            (settings.digest != tx.before && settings.digest != tx.after)) {
            ok = false;
        } else {
            for (IP ip : tx.deleted) {
                auto kind = tx.removals.at(ip);
                if (!createRoute(ip, tx.link, kind == Kind::Native) || inspect(ip, tx.link) != kind)
                    ok = false;
                else if (kind == Kind::Leased && active.count(ip) && settings.digest == tx.after)
                    // REJECTED reaches the GUI before it can restore the original HKCU bytes.
                    active.at(ip).restoreDeadline = GetTickCount64() + 3000;
            }
        }
    }
    pending.reset();
    return ok && retiring.empty();
}

bool applied(const Pending& tx) {
    if (!live(tx.link))
        return false;
    for (IP ip : tx.additions)
        if (inspect(ip, tx.link) != Kind::Leased || !bestIs(ip, tx.link.physical))
            return false;
    for (const auto& item : tx.removals)
        if (inspect(item.first, tx.link) != Kind::Absent || !bestIs(item.first, tx.link.vpn))
            return false;
    return true;
}

template<class T> T field(const std::string& data, size_t at) {
    T value{};
    std::memcpy(&value, data.data() + at, sizeof(value));
    return value;
}

bool prepare(const std::string& msg, Pending& tx) {
    constexpr size_t header = 88;
    if (msg.size() < header || msg.compare(0, 4, "ALR1") != 0 || !retiring.empty())
        return false;
    const unsigned adds = field<uint16_t>(msg, 20);
    const unsigned drops = field<uint16_t>(msg, 22);
    if (adds + drops == 0 || adds + drops > 128 || msg.size() != header + 4 * (adds + drops) ||
        active.size() + adds > 512)
        return false;
    const Link expected{field<DWORD>(msg, 4), field<DWORD>(msg, 8),
                        field<DWORD>(msg, 12), field<IP>(msg, 16)};
    Snapshot settings;
    if (!readLink(tx.link) || !same(tx.link, expected) || !readSettings(owner, settings))
        return false;
    tx.before = msg.substr(24, 32);
    tx.after = msg.substr(56, 32);
    if (tx.before != settings.digest || tx.before == tx.after)
        return false;
    tx.profile = settings.profile;
    tx.desired = settings.ips;
    if (!active.empty() && (!same(tx.link, bound) || tx.profile != profile))
        return false;

    std::set<IP> seen;
    for (unsigned i = 0; i < adds + drops; ++i) {
        IP ip = _byteswap_ulong(field<IP>(msg, header + 4 * i));
        if (!seen.insert(ip).second || !validAddress(ip) || protectedDns(ip))
            return false;
        const auto kind = inspect(ip, tx.link);
        if (i < adds) {
            if (kind != Kind::Absent || active.count(ip) || !bestIs(ip, tx.link.vpn) ||
                !tx.desired.insert(ip).second)
                return false;
            tx.additions.insert(ip);
        } else {
            if (kind == Kind::Conflict || !tx.desired.erase(ip) ||
                (kind == Kind::Leased && !active.count(ip)) ||
                (kind == Kind::Native && active.count(ip)) ||
                !bestIs(ip, kind == Kind::Absent ? tx.link.vpn : tx.link.physical))
                return false;
            tx.removals.emplace(ip, kind);
        }
    }
    return true;
}

bool stage(Pending& tx) {
    if (!live(tx.link))
        return false;
    for (const auto& item : tx.removals) {
        if (item.second == Kind::Absent)
            continue;
        if (!deleteRoute(item.first, tx.link, item.second))
            return false;
        tx.deleted.insert(item.first);
    }
    for (IP ip : tx.additions) {
        HANDLE permit = openPermit(ip, tx.link);
        if (!permit)
            return false;
        tx.staged.emplace(ip, Lease{permit, GetTickCount64()});
        if (!createRoute(ip, tx.link))
            return false;
        tx.created.insert(ip);
    }
    return applied(tx);
}

bool finalize(Pending& tx) {
    Snapshot settings;
    if (!readSettings(owner, settings) || settings.profile != tx.profile ||
        settings.digest != tx.after || settings.ips != tx.desired || !applied(tx))
        return false;
    for (const auto& item : tx.removals) {
        auto found = active.find(item.first);
        if (found != active.end()) {
            retire(found->second.permit);
            active.erase(found);
        }
    }
    bound = tx.link;
    profile = tx.profile;
    active.merge(tx.staged);
    return true;
}
} // namespace

std::string processRequest(const std::string& message, const std::wstring& ownerSid) {
    if (owner.empty())
        owner = ownerSid;
    if (owner != ownerSid)
        return "DENIED";
    if (pending) {
        if (message == "COMMIT" && finalize(*pending)) {
            pending.reset();
            retryClose();
            return retiring.empty() ? "OK" : "UNKNOWN";
        }
        if (!rollback())
            return "UNKNOWN";
        return message == "ABORT" ? "OK" : "REJECTED";
    }
    if (message == "PING")
        return "OK";
    Pending tx;
    if (!prepare(message, tx))
        return "REJECTED";
    pending.emplace(std::move(tx));
    if (!stage(*pending))
        return rollback() ? "REJECTED" : "UNKNOWN";
    return "READY";
}

void onDisconnect() {
    rollback();
}

void onTick() {
    retryClose();
    if (pending || active.empty())
        return;
    Snapshot settings;
    bool valid = live(bound) && readSettings(owner, settings) && profile == settings.profile;
    const auto now = GetTickCount64();
    for (auto it = active.begin(); it != active.end();) {
        const IP ip = it->first;
        auto& lease = it->second;
        const bool owned = inspect(ip, bound) == Kind::Leased;
        if (settings.ips.count(ip))
            lease.restoreDeadline = 0;
        bool keep = valid && owned && (settings.ips.count(ip) || now < lease.restoreDeadline)
                    && bestIs(ip, bound.physical);
        if (keep && now - lease.renewed >= 25000) {
            keep = !protectedDns(ip) && renewRoute(ip, bound);
            if (keep)
                lease.renewed = now;
        }
        if (!keep) {
            retire(lease.permit);
            if (owned)
                deleteRoute(ip, bound, Kind::Leased);
            it = active.erase(it);
        } else {
            ++it;
        }
    }
}

void onShutdown() {
    rollback();
    for (const auto& item : active) {
        retire(item.second.permit);
        deleteRoute(item.first, bound, Kind::Leased);
    }
    active.clear();
    retryClose();
}
