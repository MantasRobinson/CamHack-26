`timescale 1ns / 1ps

module cmd_framer
    import oos8_pkg::*;
#(
    parameter int unsigned TIMEOUT_CLKS = 1_000_000 // 10 ms @ 100 MHz
) (
    input  logic       clk,
    input  logic       rst,
    input  logic       s_valid,
    output logic       s_ready,
    input  logic [7:0] s_data,
    output logic       m_valid,
    input  logic       m_ready,
    output cmd_t       m_cmd,
    output logic       timeout_err
);
    typedef enum logic [1:0] {
        S_SYNC,
        S_COLLECT,
        S_OUTPUT
    } framer_state_e;

    framer_state_e state    = S_SYNC;
    logic [2:0]    byte_idx = 3'd0;
    logic [7:0]    checksum = 8'd0;
    logic [23:0]   wd_cnt   = 24'd0;

    assign s_ready = (state != S_OUTPUT);
    assign m_valid = (state == S_OUTPUT);

    always_ff @(posedge clk) begin
        timeout_err <= 1'b0;

        if (rst) begin
            state    <= S_SYNC;
            byte_idx <= 3'd0;
            checksum <= 8'd0;
            wd_cnt   <= 24'd0;
            m_cmd    <= '0;
        end else begin
            unique case (state)
                S_SYNC: begin
                    wd_cnt <= 24'd0;
                    if (s_valid && s_data == FRAME_SYNC) begin
                        state    <= S_COLLECT;
                        byte_idx <= 3'd0;
                        checksum <= 8'd0;
                    end
                end

                S_COLLECT: begin
                    if (s_valid) begin
                        wd_cnt <= 24'd0;
                        unique case (byte_idx)
                            3'd0: m_cmd.op <= s_data;
                            3'd1: m_cmd.a  <= s_data;
                            3'd2: m_cmd.b  <= s_data;
                            3'd3: m_cmd.c  <= s_data;
                            3'd4: m_cmd.d  <= s_data;
                            3'd5: m_cmd.e  <= s_data;
                            default: ;
                        endcase
                        if (byte_idx == 3'd6) begin
                            m_cmd.bad <= (checksum != s_data);
                            state     <= S_OUTPUT;
                        end else begin
                            checksum <= checksum + s_data;
                            byte_idx <= byte_idx + 3'd1;
                        end
                    end else if (wd_cnt == 24'(TIMEOUT_CLKS - 1)) begin
                        timeout_err <= 1'b1;
                        state       <= S_SYNC;
                        wd_cnt      <= 24'd0;
                    end else begin
                        wd_cnt <= wd_cnt + 24'd1;
                    end
                end

                S_OUTPUT: begin
                    if (m_ready) begin
                        state <= S_SYNC;
                    end
                end

                default: state <= S_SYNC;
            endcase
        end
    end
endmodule