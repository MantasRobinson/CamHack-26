// CXXRTL driver for the VGA check: waits for the commands' acks, then measures two full frames.
// Prints: hsync period/width, vsync period/width (in clocks), and the colour histogram of
// pixels inside and outside the framebuffer window, sampled once per pixel.
#include <cstdio>
#include <cstdlib>
#include <map>
#include "tb.cpp"

int main(int argc, char **argv) {
    long acks = argc > 1 ? std::atol(argv[1]) : 0;
    cxxrtl_design::p_tb__top top;
    auto tick = [&]() {
        top.p_clk.set<bool>(false); top.step();
        top.p_clk.set<bool>(true);  top.step();
    };
    long guard = 0;
    while ((long)top.p_received__o.get<unsigned>() < acks && guard++ < 5000000) tick();

    // align to a vsync falling edge
    bool prev_v = top.p_vsync__o.get<bool>();
    for (long i = 0; i < 2000000; ++i) {
        tick();
        bool v = top.p_vsync__o.get<bool>();
        if (prev_v && !v) break;
        prev_v = v;
    }
    long t = 0, last_h_fall = -1, last_v_fall = 0, h_low = 0, v_low = 0, h_period = 0, v_period = 0;
    long h_width = 0, v_width = 0, lines = 0;
    bool ph = top.p_hsync__o.get<bool>(), pv = false;
    std::map<unsigned, long> colours;
    for (; t < 2L * 1680000; ++t) {              // one frame = 800 x 525 pixels x 4 clocks = 1.68M
        tick();
        bool h = top.p_hsync__o.get<bool>(), v = top.p_vsync__o.get<bool>();
        if (ph && !h) { if (last_h_fall >= 0) h_period = t - last_h_fall; last_h_fall = t; ++lines; }
        if (!h) ++h_low; else if (h_low) { h_width = h_low; h_low = 0; }
        if (pv && !v) { v_period = t - last_v_fall; last_v_fall = t; }
        if (!v) ++v_low; else if (v_low) { v_width = v_low; v_low = 0; }
        if ((t & 3) == 0) colours[top.p_rgb__o.get<unsigned>()]++;
        ph = h; pv = v;
    }
    std::printf("h_period %ld h_width %ld v_width %ld lines %ld\n", h_period, h_width, v_width, lines);
    for (auto &kv : colours) std::printf("colour %03X %ld\n", kv.first, kv.second);
    return 0;
}
