# Run from fpga/: vivado -mode batch -source scripts/build.tcl
set part xc7a35tcpg236-1
file mkdir build

read_verilog -sv [list \
    rtl/oos8_pkg.sv \
    rtl/uart_rx.sv \
    rtl/uart_tx.sv \
    rtl/sync_fifo.sv \
    rtl/cmd_framer.sv \
    rtl/fb_mem.sv \
    rtl/raster_core.sv \
    rtl/seg7_hex.sv \
    rtl/basys3_top.sv \
]
read_xdc constraints/basys3.xdc

synth_design -top basys3_top -part $part
report_utilization -file build/util_synth.rpt

opt_design
place_design
route_design

report_timing_summary -file build/timing.rpt
report_utilization    -file build/util.rpt
report_drc            -file build/drc.rpt

set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
puts "=== IMPLEMENTATION COMPLETE: WNS = ${wns} ns ==="
if {$wns < 0} {
    error "TIMING FAILED (WNS = ${wns} ns < 0)"
}

write_bitstream -force build/basys3_top.bit