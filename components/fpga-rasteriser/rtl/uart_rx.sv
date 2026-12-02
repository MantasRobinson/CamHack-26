`timescale 1ns / 1ps

module uart_rx #(
    parameter int unsigned CLK_FREQ  = 100_000_000,
    parameter int unsigned BAUD_RATE = 115_200
) (
    input  logic       clk,
    input  logic       rst,
    input  logic       rx,
    output logic       m_valid,
    output logic [7:0] m_data,
    output logic       framing_err
);
    localparam int unsigned CLKS_PER_BIT = CLK_FREQ / BAUD_RATE;
    localparam int unsigned HALF_BIT     = CLKS_PER_BIT / 2;

    typedef enum logic [1:0] {
        S_IDLE,
        S_START,
        S_DATA,
        S_STOP
    } rx_state_e;

    (* ASYNC_REG = "TRUE" *) logic rx_s1 = 1'b1;
    (* ASYNC_REG = "TRUE" *) logic rx_s2 = 1'b1;
    logic rx_prev = 1'b1;

    always_ff @(posedge clk) begin
        if (rst) begin
            rx_s1   <= 1'b1;
            rx_s2   <= 1'b1;
            rx_prev <= 1'b1;
        end else begin
            rx_s1   <= rx;
            rx_s2   <= rx_s1;
            rx_prev <= rx_s2;
        end
    end

    rx_state_e   state   = S_IDLE;
    logic [15:0] cnt     = 16'd0;
    logic [2:0]  bit_idx = 3'd0;
    logic [7:0]  sh      = 8'd0;

    always_ff @(posedge clk) begin
        m_valid     <= 1'b0;
        framing_err <= 1'b0;

        if (rst) begin
            state   <= S_IDLE;
            cnt     <= 16'd0;
            bit_idx <= 3'd0;
            sh      <= 8'd0;
            m_data  <= 8'd0;
        end else begin
            unique case (state)
                S_IDLE: begin
                    cnt     <= 16'd0;
                    bit_idx <= 3'd0;
                    if (rx_prev && !rx_s2) begin
                        state <= S_START;
                    end
                end

                S_START: begin
                    if (cnt == 16'(HALF_BIT - 2)) begin
                        cnt <= 16'd0;
                        if (!rx_s2) begin
                            state   <= S_DATA;
                            bit_idx <= 3'd0;
                        end else begin
                            state <= S_IDLE;
                        end
                    end else begin
                        cnt <= cnt + 16'd1;
                    end
                end

                S_DATA: begin
                    if (cnt == 16'(CLKS_PER_BIT - 1)) begin
                        cnt <= 16'd0;
                        sh  <= {rx_s2, sh[7:1]};
                        if (bit_idx == 3'd7) state <= S_STOP;
                        else                 bit_idx <= bit_idx + 3'd1;
                    end else begin
                        cnt <= cnt + 16'd1;
                    end
                end

                S_STOP: begin
                    if (cnt == 16'(CLKS_PER_BIT - 1)) begin
                        cnt   <= 16'd0;
                        state <= S_IDLE;
                        if (rx_s2) begin
                            m_valid <= 1'b1;
                            m_data  <= sh;
                        end else begin
                            framing_err <= 1'b1;
                        end
                    end else begin
                        cnt <= cnt + 16'd1;
                    end
                end
            endcase
        end
    end
endmodule