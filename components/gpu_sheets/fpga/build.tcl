# Build the OoS-8 GPU bitstream for the Basys 3 (Artix-7 xc7a35tcpg236-1), non-project mode.
#   vivado -mode batch -source build.tcl
# Output: build/oos8_gpu.bit, plus utilization and timing reports in build/.

set root  [file dirname [file normalize [info script]]]
set part  xc7a35tcpg236-1
set out   $root/build
file mkdir $out

# $readmemb("font.mem") / $readmemh("decimal.mem") are relative paths: run synthesis from rtl/
cd $root/rtl

read_verilog [list $root/rtl/uart.v $root/rtl/gpu_core.v $root/rtl/video.v $root/rtl/top_basys3.v]
read_xdc $root/basys3.xdc

synth_design -top top_basys3 -part $part
opt_design
place_design
route_design

report_utilization    -file $out/utilization.rpt
report_timing_summary -file $out/timing.rpt
set wns [get_property SLACK [get_timing_paths -max_paths 1 -nworst 1 -setup]]
puts "Worst setup slack: $wns ns (must be >= 0 for 100 MHz)"

write_bitstream -force $out/oos8_gpu.bit
puts "Bitstream: $out/oos8_gpu.bit"
