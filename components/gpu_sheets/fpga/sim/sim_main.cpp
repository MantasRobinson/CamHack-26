// CXXRTL driver: clocks tb_top and prints every byte the board sends back (hex, one per line).
// Usage: sim.exe <max_cycles> <bytes_expected>   (stops early once enough bytes arrived)
#include <cstdio>
#include <cstdlib>
#include "tb.cpp"

int main(int argc, char **argv) {
    long max_cycles = argc > 1 ? std::atol(argv[1]) : 1000000;
    long expected = argc > 2 ? std::atol(argv[2]) : -1;
    cxxrtl_design::p_tb__top top;
    long got = 0, cycle = 0;
    for (; cycle < max_cycles; ++cycle) {
        top.p_clk.set<bool>(false);
        top.step();
        top.p_clk.set<bool>(true);
        top.step();
        if (top.p_cap__valid__o.get<bool>()) {
            std::printf("%02X\n", top.p_cap__data__o.get<unsigned>());
            if (++got == expected) { ++cycle; break; }
        }
    }
    std::fprintf(stderr, "cycles=%ld bytes=%ld\n", cycle, got);
    return 0;
}
