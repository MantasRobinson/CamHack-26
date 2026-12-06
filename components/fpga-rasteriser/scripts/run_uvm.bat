@echo off
REM Run from the fpga\ directory inside a Vivado command shell (settings64.bat sourced)
setlocal
call xvlog -sv -L uvm ^
  rtl/oos8_pkg.sv ^
  rtl/uart_rx.sv ^
  rtl/uart_tx.sv ^
  rtl/sync_fifo.sv ^
  rtl/cmd_framer.sv ^
  rtl/fb_mem.sv ^
  rtl/raster_core.sv ^
  rtl/seg7_hex.sv ^
  rtl/basys3_top.sv ^
  sim/oos8_uart_if.sv ^
  sim/oos8_uvm_pkg.sv ^
  sim/tb_uvm_top.sv || exit /b 1

call xelab -L uvm -timescale 1ns/1ps tb_uvm_top -s oos8_uvm_sim || exit /b 1
call xsim oos8_uvm_sim -testplusarg "UVM_TESTNAME=oos8_full_test" -runall || exit /b 1
endlocal