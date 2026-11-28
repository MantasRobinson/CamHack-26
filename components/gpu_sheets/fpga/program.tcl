# Program the Basys 3 over USB (JTAG) with the bitstream from build.tcl.
#   vivado -mode batch -source program.tcl
# This loads the design into the FPGA until power-off (not into flash).

set root [file dirname [file normalize [info script]]]
open_hw_manager
connect_hw_server
open_hw_target
set dev [lindex [get_hw_devices xc7a35t*] 0]
current_hw_device $dev
set_property PROGRAM.FILE $root/build/oos8_gpu.bit $dev
program_hw_devices $dev
puts "Programmed [get_property NAME $dev]"
close_hw_target
disconnect_hw_server
close_hw_manager
