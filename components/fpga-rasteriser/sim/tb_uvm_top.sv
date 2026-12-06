`timescale 1ns / 1ps

module tb_uvm_top;
    import uvm_pkg::*;
    import oos8_uvm_pkg::*;

    logic clk = 1'b0;
    always #5 clk = ~clk; // 100 MHz

    oos8_uart_if #(.CLK_FREQ(16), .BAUD_RATE(2)) u_if (.clk(clk));

    basys3_top #(
        .CLK_FREQ     (16),
        .BAUD_RATE    (2),
        .TIMEOUT_CLKS (400),
        .WITH_SEG7    (1'b0),
        .FONT_FILE    ("mem/font.mem"),
        .DEC_FILE     ("mem/decimal.mem"),
        .TILE_FILE    ("mem/tiles.mem")
    ) u_dut (
        .clk  (clk),
        .btnC (u_if.rst),
        .sw   (u_if.sw),
        .RsRx (u_if.rs_rx),
        .RsTx (u_if.rs_tx),
        .seg  (u_if.seg),
        .dp   (u_if.dp),
        .an   (u_if.an),
        .led  (u_if.led)
    );

    initial begin
        u_if.rst = 1'b1;
        u_if.sw  = 2'b00;
        repeat (10) @(posedge clk);
        u_if.rst = 1'b0;
    end

    initial begin
        uvm_config_db#(uart_vif_t)::set(null, "*", "vif", u_if);
        run_test("oos8_full_test");
    end
endmodule