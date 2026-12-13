#include <winsock2.h>
#include <ws2tcpip.h>
#include "../service/routes.h"

#include <cstdio>
#include <cstring>

namespace {

constexpr uint32_t ip(unsigned a, unsigned b, unsigned c, unsigned d)
{
    return (a << 24) | (b << 16) | (c << 8) | d;
}

bool check(bool condition, const char* message)
{
    if (!condition)
        std::fprintf(stderr, "FAIL: %s\n", message);
    return condition;
}

bool testPublicAddresses()
{
    constexpr uint32_t publicAddresses[] = {
        ip(1, 1, 1, 1), ip(8, 8, 8, 8), ip(100, 63, 255, 255), ip(100, 128, 0, 0),
        ip(172, 15, 255, 255), ip(172, 32, 0, 0), ip(192, 0, 0, 9), ip(192, 0, 0, 10),
        ip(198, 17, 255, 255), ip(198, 20, 0, 0), ip(223, 255, 255, 255),
    };
    constexpr uint32_t specialAddresses[] = {
        ip(0, 0, 0, 0), ip(0, 1, 0, 1), ip(10, 1, 2, 3), ip(100, 64, 0, 0),
        ip(100, 127, 255, 255), ip(127, 0, 0, 1), ip(169, 254, 0, 1),
        ip(172, 16, 0, 0), ip(172, 31, 255, 255), ip(192, 0, 0, 8), ip(192, 0, 0, 11),
        ip(192, 0, 0, 170), ip(192, 0, 2, 1), ip(192, 168, 11, 1), ip(198, 18, 0, 0),
        ip(198, 19, 255, 255), ip(198, 51, 100, 1), ip(203, 0, 113, 1), ip(224, 0, 0, 0),
        ip(239, 255, 255, 255), ip(240, 0, 0, 0), ip(255, 255, 255, 255),
    };
    bool pass = true;
    for (const auto address : publicAddresses) {
        if (!validAddress(address)) {
            std::fprintf(stderr, "FAIL: public address %08x rejected\n", address);
            pass = false;
        }
    }
    for (const auto address : specialAddresses) {
        if (validAddress(address)) {
            std::fprintf(stderr, "FAIL: special address %08x accepted\n", address);
            pass = false;
        }
    }
    return pass;
}

} // namespace

int main(int argc, char** argv)
{
    bool pass = testPublicAddresses();
    pass &= check(!bestIs(ip(1, 1, 1, 1), 0), "invalid interface rejected");
    pass &= check(inspect(ip(1, 1, 1, 1), {}) == RouteKind::Conflict, "missing link fails closed");

    Link link{1, 1, 1, 1};
    if (readLink(link)) {
        pass &= check(link.tunnel && link.vpn && link.physical && link.gateway &&
                      link.vpn != link.physical, "link reports a tunnel and distinct interfaces");
        pass &= check(inspect(ip(127, 0, 0, 1), link) == RouteKind::Conflict,
                      "loopback never produces an actionable route");
        std::puts("Active link found.");
    } else {
        pass &= check(!link.tunnel && !link.vpn && !link.physical && !link.gateway,
                      "failed link check clears its output");
        if (argc > 1 && std::strcmp(argv[1], "--require-link") == 0)
            pass &= check(false, "an active Amnezia link is required for this run");
        else
            std::puts("Active link unavailable; checked failure output.");
    }

    if (argc > 2) {
        IN_ADDR dns{};
        if (InetPtonA(AF_INET, argv[2], &dns) == 1) {
            pass &= check(protectedDns(ntohl(dns.s_addr)),
                          "configured IPv4 DNS server is protected");
        } else {
            pass &= check(false, "DNS test address is malformed");
        }
    }
    if (argc > 3) {
        IN_ADDR destination{};
        if (InetPtonA(AF_INET, argv[3], &destination) == 1 && link.tunnel) {
            const auto address = ntohl(destination.s_addr);
            pass &= check(!protectedDns(address), "unconfigured IPv4 address is not protected as DNS");
            pass &= check(inspect(address, link) == RouteKind::Absent, "no exact route matches the address");
            pass &= check(bestIs(address, link.vpn), "public probe uses the VPN interface");
        } else {
            pass &= check(false, "absent-route test requires a valid IPv4 address and an active link");
        }
    }
    if (pass)
        std::puts("Route validation tests passed.");
    return pass ? 0 : 1;
}
