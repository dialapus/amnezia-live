#include <winsock2.h>
#include <ws2tcpip.h>
#include "routes.h"

#include <iphlpapi.h>
#include <ipifcons.h>
#include <initguid.h>
#include <fwpmu.h>

#include <cwchar>
#include <memory>
#include <new>
#include <type_traits>

namespace {

constexpr ULONG routeMetric = 24178;
constexpr ULONG leaseSeconds = 90;
constexpr ULONG infiniteLifetime = 0xffffffffUL;
constexpr GUID amneziaSublayer = {
    0xc78056ff, 0x2bc1, 0x4211, {0xaa, 0xdd, 0x7f, 0x35, 0x8d, 0xef, 0x20, 0x2d}
};

bool validGateway(uint32_t ip)
{
    const auto first = ip >> 24;
    return first > 0 && first != 127 && first < 224;
}

template<typename Table>
using MibTable = std::unique_ptr<Table, decltype(&FreeMibTable)>;

MibTable<MIB_IPFORWARD_TABLE2> routeTable()
{
    PMIB_IPFORWARD_TABLE2 table = nullptr;
    const auto status = GetIpForwardTable2(AF_INET, &table);
    MibTable<MIB_IPFORWARD_TABLE2> result(table, FreeMibTable);
    if (status != NO_ERROR)
        result.reset();
    return result;
}

bool hasIPv4(const MIB_UNICASTIPADDRESS_TABLE& addresses, NET_LUID luid)
{
    for (ULONG i = 0; i < addresses.NumEntries; ++i) {
        const auto& row = addresses.Table[i];
        if (row.InterfaceLuid.Value == luid.Value && row.Address.si_family == AF_INET &&
            row.Address.Ipv4.sin_addr.s_addr != 0)
            return true;
    }
    return false;
}

DWORD runningPid(SC_HANDLE service)
{
    SERVICE_STATUS_PROCESS status{};
    DWORD bytes = 0;
    if (!QueryServiceStatusEx(service, SC_STATUS_PROCESS_INFO,
                              reinterpret_cast<BYTE*>(&status), sizeof(status), &bytes) ||
        status.dwCurrentState != SERVICE_RUNNING)
        return 0;
    return status.dwProcessId;
}

RouteKind readExact(uint32_t ip, const Link& link, MIB_IPFORWARD_ROW2& row)
{
    if (!validAddress(ip) || !link.physical || !validGateway(link.gateway))
        return RouteKind::Conflict;
    const auto table = routeTable();
    if (!table)
        return RouteKind::Conflict;
    const ULONG address = htonl(ip);
    const MIB_IPFORWARD_ROW2* match = nullptr;
    for (ULONG i = 0; i < table->NumEntries; ++i) {
        const auto& candidate = table->Table[i];
        if (candidate.DestinationPrefix.PrefixLength == 32 &&
            candidate.DestinationPrefix.Prefix.si_family == AF_INET &&
            candidate.DestinationPrefix.Prefix.Ipv4.sin_addr.s_addr == address) {
            if (match)
                return RouteKind::Conflict;
            match = &candidate;
        }
    }
    if (!match)
        return RouteKind::Absent;
    if (match->InterfaceIndex != link.physical || match->NextHop.si_family != AF_INET ||
        match->NextHop.Ipv4.sin_addr.s_addr != htonl(link.gateway) ||
        match->Protocol != MIB_IPPROTO_NETMGMT || match->Metric != routeMetric || match->Immortal)
        return RouteKind::Conflict;
    row = *match;
    if (row.ValidLifetime == infiniteLifetime)
        return RouteKind::Native;
    if (row.ValidLifetime >= 1 && row.ValidLifetime <= leaseSeconds)
        return RouteKind::Leased;
    return RouteKind::Conflict;
}

void setLease(MIB_IPFORWARD_ROW2& row, ULONG lifetime)
{
    row.ValidLifetime = lifetime;
    row.PreferredLifetime = lifetime;
    row.Metric = routeMetric;
    row.Protocol = MIB_IPPROTO_NETMGMT;
    row.Loopback = FALSE;
    row.AutoconfigureAddress = FALSE;
    row.Publish = FALSE;
    row.Immortal = FALSE;
}

} // namespace

bool readLink(Link& out)
{
    out = {};
    using ServiceHandle = std::unique_ptr<std::remove_pointer_t<SC_HANDLE>,
                                          decltype(&CloseServiceHandle)>;
    const ServiceHandle scm(OpenSCManagerW(nullptr, nullptr, SC_MANAGER_CONNECT),
                            CloseServiceHandle);
    if (!scm)
        return false;
    const ServiceHandle service(OpenServiceW(scm.get(), L"AmneziaWGTunnel$AmneziaVPN",
                                             SERVICE_QUERY_STATUS),
                                CloseServiceHandle);
    if (!service)
        return false;
    Link current{};
    current.tunnel = runningPid(service.get());
    if (!current.tunnel)
        return false;

    const auto routes = routeTable();
    if (!routes)
        return false;
    PMIB_UNICASTIPADDRESS_TABLE rawAddresses = nullptr;
    const auto status = GetUnicastIpAddressTable(AF_INET, &rawAddresses);
    const MibTable<MIB_UNICASTIPADDRESS_TABLE> addresses(rawAddresses, FreeMibTable);
    if (status != NO_ERROR || !addresses)
        return false;

    for (ULONG i = 0; i < routes->NumEntries; ++i) {
        const auto& row = routes->Table[i];
        if (row.DestinationPrefix.PrefixLength != 0 ||
            row.DestinationPrefix.Prefix.si_family != AF_INET ||
            row.DestinationPrefix.Prefix.Ipv4.sin_addr.s_addr != 0)
            continue;

        MIB_IF_ROW2 adapter{};
        adapter.InterfaceLuid = row.InterfaceLuid;
        adapter.InterfaceIndex = row.InterfaceIndex;
        if (!row.InterfaceIndex || !row.ValidLifetime || GetIfEntry2(&adapter) != NO_ERROR ||
            adapter.InterfaceIndex != row.InterfaceIndex || adapter.OperStatus != IfOperStatusUp ||
            adapter.MediaConnectState != MediaConnectStateConnected ||
            !hasIPv4(*addresses, adapter.InterfaceLuid))
            return false;

        if (std::wcscmp(adapter.Alias, L"AmneziaVPN") == 0) {
            if (current.vpn)
                return false;
            current.vpn = row.InterfaceIndex;
        } else {
            if (current.physical || !adapter.InterfaceAndOperStatusFlags.HardwareInterface ||
                (adapter.Type != IF_TYPE_ETHERNET_CSMACD && adapter.Type != IF_TYPE_IEEE80211) ||
                row.NextHop.si_family != AF_INET)
                return false;
            current.physical = row.InterfaceIndex;
            current.gateway = ntohl(row.NextHop.Ipv4.sin_addr.s_addr);
            if (!validGateway(current.gateway))
                return false;
        }
    }
    if (!current.vpn || !current.physical || current.vpn == current.physical ||
        runningPid(service.get()) != current.tunnel)
        return false;
    out = current;
    return true;
}

bool validAddress(uint32_t ip)
{
    if (!validGateway(ip))
        return false;
    // Match ipaddress.IPv4Address in the existing Python 3.12 application.
    if (ip == 0xc0000009u || ip == 0xc000000au)
        return true; // Globally reachable protocol anycast.
    struct Prefix {
        uint32_t network;
        uint32_t mask;
    };
    constexpr Prefix excluded[] = {
        {0x0a000000u, 0xff000000u}, // 10.0.0.0/8
        {0x64400000u, 0xffc00000u}, // 100.64.0.0/10
        {0xa9fe0000u, 0xffff0000u}, // 169.254.0.0/16
        {0xac100000u, 0xfff00000u}, // 172.16.0.0/12
        {0xc0000000u, 0xffffff00u}, // 192.0.0.0/24
        {0xc0000200u, 0xffffff00u}, // 192.0.2.0/24
        {0xc0a80000u, 0xffff0000u}, // 192.168.0.0/16
        {0xc6120000u, 0xfffe0000u}, // 198.18.0.0/15
        {0xc6336400u, 0xffffff00u}, // 198.51.100.0/24
        {0xcb007100u, 0xffffff00u}, // 203.0.113.0/24
    };
    for (const auto& prefix : excluded) {
        if ((ip & prefix.mask) == prefix.network)
            return false;
    }
    return true;
}

bool protectedDns(uint32_t ip)
{
    constexpr ULONG flags = GAA_FLAG_INCLUDE_ALL_INTERFACES | GAA_FLAG_SKIP_UNICAST |
                            GAA_FLAG_SKIP_ANYCAST | GAA_FLAG_SKIP_MULTICAST |
                            GAA_FLAG_SKIP_FRIENDLY_NAME;
    ULONG size = 15 * 1024;
    for (int attempt = 0; attempt < 3; ++attempt) {
        auto buffer = std::unique_ptr<BYTE[]>(new (std::nothrow) BYTE[size]);
        if (!buffer)
            return true;
        const auto adapters = reinterpret_cast<PIP_ADAPTER_ADDRESSES>(buffer.get());
        const auto status = GetAdaptersAddresses(AF_UNSPEC, flags, nullptr, adapters, &size);
        if (status == ERROR_BUFFER_OVERFLOW)
            continue;
        if (status != NO_ERROR)
            return true;
        for (auto adapter = adapters; adapter; adapter = adapter->Next) {
            for (auto server = adapter->FirstDnsServerAddress; server; server = server->Next) {
                const auto& address = server->Address;
                if (!address.lpSockaddr || address.iSockaddrLength < sizeof(ADDRESS_FAMILY))
                    return true;
                if (address.lpSockaddr->sa_family == AF_INET) {
                    if (address.iSockaddrLength < sizeof(SOCKADDR_IN))
                        return true;
                    const auto ipv4 = reinterpret_cast<const SOCKADDR_IN*>(address.lpSockaddr);
                    if (ipv4->sin_addr.s_addr == htonl(ip))
                        return true;
                }
            }
        }
        return false;
    }
    return true;
}

RouteKind inspect(uint32_t ip, const Link& link)
{
    MIB_IPFORWARD_ROW2 row{};
    return readExact(ip, link, row);
}

bool bestIs(uint32_t ip, DWORD index)
{
    DWORD best = 0;
    return index && GetBestInterface(htonl(ip), &best) == NO_ERROR && best == index;
}

bool createRoute(uint32_t ip, const Link& link, bool native)
{
    MIB_IPFORWARD_ROW2 row{};
    if (readExact(ip, link, row) != RouteKind::Absent)
        return false;
    InitializeIpForwardEntry(&row);
    row.InterfaceIndex = link.physical;
    row.DestinationPrefix.Prefix.Ipv4.sin_family = AF_INET;
    row.DestinationPrefix.Prefix.Ipv4.sin_addr.s_addr = htonl(ip);
    row.DestinationPrefix.PrefixLength = 32;
    row.NextHop.Ipv4.sin_family = AF_INET;
    row.NextHop.Ipv4.sin_addr.s_addr = htonl(link.gateway);
    setLease(row, native ? infiniteLifetime : leaseSeconds);
    return CreateIpForwardEntry2(&row) == NO_ERROR;
}

bool renewRoute(uint32_t ip, const Link& link)
{
    MIB_IPFORWARD_ROW2 row{};
    if (readExact(ip, link, row) != RouteKind::Leased)
        return false;
    setLease(row, leaseSeconds);
    return SetIpForwardEntry2(&row) == NO_ERROR;
}

bool deleteRoute(uint32_t ip, const Link& link, RouteKind expected)
{
    MIB_IPFORWARD_ROW2 row{};
    if (expected != RouteKind::Native && expected != RouteKind::Leased)
        return false;
    return readExact(ip, link, row) == expected && DeleteIpForwardEntry2(&row) == NO_ERROR;
}

HANDLE openPermit(uint32_t ip, const Link& link)
{
    if (!validAddress(ip) || !link.physical)
        return nullptr;
    NET_LUID luid{};
    if (ConvertInterfaceIndexToLuid(link.physical, &luid) != NO_ERROR || !luid.Value)
        return nullptr;

    wchar_t name[] = L"Amnezia Live";
    FWPM_SESSION0 session{};
    session.displayData.name = name;
    session.flags = FWPM_SESSION_FLAG_DYNAMIC;
    session.txnWaitTimeoutInMSec = 4000;
    HANDLE engine = nullptr;
    if (FwpmEngineOpen0(nullptr, RPC_C_AUTHN_WINNT, nullptr, &session, &engine) != ERROR_SUCCESS)
        return nullptr;

    FWPM_FILTER_CONDITION0 conditions[2]{};
    conditions[0].fieldKey = FWPM_CONDITION_IP_REMOTE_ADDRESS;
    conditions[0].matchType = FWP_MATCH_EQUAL;
    conditions[0].conditionValue.type = FWP_UINT32;
    conditions[0].conditionValue.uint32 = ip;
    conditions[1].fieldKey = FWPM_CONDITION_IP_LOCAL_INTERFACE;
    conditions[1].matchType = FWP_MATCH_EQUAL;
    conditions[1].conditionValue.type = FWP_UINT64;
    conditions[1].conditionValue.uint64 = &luid.Value;

    wchar_t description[] = L"Temporary outbound IPv4 exception";
    FWPM_FILTER0 filter{};
    filter.displayData.name = name;
    filter.displayData.description = description;
    filter.layerKey = FWPM_LAYER_ALE_AUTH_CONNECT_V4;
    filter.subLayerKey = amneziaSublayer;
    filter.weight.type = FWP_UINT8;
    filter.weight.uint8 = 13;
    filter.numFilterConditions = 2;
    filter.filterCondition = conditions;
    filter.action.type = FWP_ACTION_PERMIT;
    if (FwpmFilterAdd0(engine, &filter, nullptr, nullptr) != ERROR_SUCCESS) {
        FwpmEngineClose0(engine);
        return nullptr;
    }
    return engine;
}

bool closePermit(HANDLE permit)
{
    return !permit || FwpmEngineClose0(permit) == ERROR_SUCCESS;
}
