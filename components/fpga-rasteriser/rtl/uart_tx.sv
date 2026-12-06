`timescale 1ns / 1ps

module uart_tx #(
    parameter int unsigned CLK_FREQ  = 100_000_000,
    parameter int unsigned BAUD_RATE = 115_200
) (
    input  logic       clk,
    input  logic       rst,
    input  logic       s_valid,
    output logic       s_ready,
    input  logic [7:0] s_data,
    output logic       tx,
    output logic       busy
);
    localparam int unsigned CLKS_PER_BIT = CLK_FREQ / BAUD_RATE;

    logic        active  = 1'b0;
    logic [8:0]  sh      = 9'h1FF;
    logic [3:0]  bit_cnt = 4'd0;
    logic [15:0] cnt     = 16'd0;

    assign s_ready = !active;
    assign busy    = active;

    always_ff @(posedge clk) begin
        if (rst) begin
            active  <= 1'b0;
            tx      <= 1'b1;
            sh      <= 9'h1FF;
            bit_cnt <= 4'd0;
            cnt     <= 16'd0;
        end else if (!active) begin
            tx <= 1'b1;
            if (s_valid) begin
                active  <= 1'b1;
                tx      <= 1'b0;
                sh      <= {1'b1, s_data};
                bit_cnt <= 4'd0;
                cnt     <= 16'd0;
            end
        end else if (cnt == 16'(CLKS_PER_BIT - 1)) begin
            cnt <= 16'd0;
            if (bit_cnt == 4'd9) begin
                active <= 1'b0;
                tx     <= 1'b1;
            end else begin
                bit_cnt <= bit_cnt + 4'd1;
                tx      <= sh[0];
                sh      <= {1'b1, sh[8:1]};
            end
        end else begin
            cnt <= cnt + 16'd1;
        end
    end
endmodule