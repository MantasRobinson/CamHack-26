`timescale 1ns / 1ps

module sync_fifo #(
    parameter int unsigned WIDTH = 8,
    parameter int unsigned DEPTH = 64
) (
    input  logic                     clk,
    input  logic                     rst,
    input  logic                     s_valid,
    output logic                     s_ready,
    input  logic [WIDTH-1:0]         s_data,
    output logic                     m_valid,
    input  logic                     m_ready,
    output logic [WIDTH-1:0]         m_data,
    output logic [$clog2(DEPTH):0]   count,
    output logic                     overflow
);
    localparam int unsigned ADDR_W = $clog2(DEPTH);

    (* ram_style = "distributed" *) logic [WIDTH-1:0] mem [0:DEPTH-1];

    logic [ADDR_W:0] wr_ptr = '0;
    logic [ADDR_W:0] rd_ptr = '0;

    logic full, empty, do_push, do_pop;

    assign full    = (wr_ptr[ADDR_W] != rd_ptr[ADDR_W]) &&
                     (wr_ptr[ADDR_W-1:0] == rd_ptr[ADDR_W-1:0]);
    assign empty   = (wr_ptr == rd_ptr);
    assign s_ready = !full;
    assign m_valid = !empty;
    assign m_data  = mem[rd_ptr[ADDR_W-1:0]];
    assign count   = wr_ptr - rd_ptr;
    assign do_push = s_valid && s_ready;
    assign do_pop  = m_valid && m_ready;

    always_ff @(posedge clk) begin
        if (rst) begin
            wr_ptr   <= '0;
            rd_ptr   <= '0;
            overflow <= 1'b0;
        end else begin
            overflow <= s_valid && full;
            if (do_push) begin
                mem[wr_ptr[ADDR_W-1:0]] <= s_data;
                wr_ptr                  <= wr_ptr + {{ADDR_W{1'b0}}, 1'b1};
            end
            if (do_pop) begin
                rd_ptr <= rd_ptr + {{ADDR_W{1'b0}}, 1'b1};
            end
        end
    end
endmodule