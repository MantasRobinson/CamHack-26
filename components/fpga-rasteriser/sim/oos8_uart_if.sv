`timescale 1ns / 1ps

interface oos8_uart_if #(
    parameter int unsigned CLK_FREQ  = 16,
    parameter int unsigned BAUD_RATE = 2   // CLKS_PER_BIT = 8 for fast full-frame UVM sim
) (
    input logic clk
);
    localparam int unsigned CLKS_PER_BIT = CLK_FREQ / BAUD_RATE;

    logic        rst   = 1'b1;
    logic [1:0]  sw    = 2'b00;
    logic        rs_rx = 1'b1; // TB -> DUT
    logic        rs_tx;        // DUT -> TB
    logic [6:0]  seg;
    logic        dp;
    logic [3:0]  an;
    logic [15:0] led;

    task automatic send_byte(input byte unsigned b);
        rs_rx = 1'b0; // start bit
        repeat (CLKS_PER_BIT) @(posedge clk);
        for (int i = 0; i < 8; i++) begin
            rs_rx = b[i];
            repeat (CLKS_PER_BIT) @(posedge clk);
        end
        rs_rx = 1'b1; // stop bit
        repeat (CLKS_PER_BIT) @(posedge clk);
    endtask

    task automatic recv_byte(output byte unsigned b);
        b = 8'h00;
        @(negedge rs_tx);
        repeat (CLKS_PER_BIT / 2) @(posedge clk);
        for (int i = 0; i < 8; i++) begin
            repeat (CLKS_PER_BIT) @(posedge clk);
            b[i] = rs_tx;
        end
        repeat (CLKS_PER_BIT) @(posedge clk); // midpoint of stop bit
    endtask
endinterface