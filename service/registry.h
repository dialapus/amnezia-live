#pragma once

#include <cstdint>
#include <set>
#include <string>

struct Snapshot {
    std::set<uint32_t> ips;  // Host byte order.
    std::string digest;     // Raw SHA-256 of ExceptSites.
    std::string profile;    // Raw SHA-256 of the UTF-8 defaultServerId.
};

// The caller validates ownerSid. A failed read does not publish a snapshot.
bool readSettings(const std::wstring& ownerSid, Snapshot& out);
