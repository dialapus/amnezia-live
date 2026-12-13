#pragma once

#include <windows.h>
#include <cstdint>

// IPv4 values are in host byte order. The tunnel field is the service PID.
struct Link {
    DWORD tunnel;
    DWORD vpn;
    DWORD physical;
    uint32_t gateway;
};

enum class RouteKind { Absent, Native, Leased, Conflict };

bool readLink(Link& out);
bool validAddress(uint32_t ip);
bool protectedDns(uint32_t ip);
RouteKind inspect(uint32_t ip, const Link& link);
bool bestIs(uint32_t ip, DWORD index);
bool createRoute(uint32_t ip, const Link& link, bool native = false);
bool renewRoute(uint32_t ip, const Link& link);
bool deleteRoute(uint32_t ip, const Link& link, RouteKind expected);
HANDLE openPermit(uint32_t ip, const Link& link);
bool closePermit(HANDLE permit);
