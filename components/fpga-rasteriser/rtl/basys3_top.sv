`timescale 1ns / 1ps

module basys3_top
    import oos8_pkg::*;
#(
    parameter int unsigned CLK_FREQ     = 100_000_000,
    parameter int unsigned BAUD_RATE    = 115_200,
    parameter int unsigned TIMEOUT_CLKS = 1_000_000,
    parameter bit          WITH_SEG7    = 1'b1,
    parameter string       FONT_FILE    = "mem/font.mem",
    parameter string       DEC_FILE     = "mem/decimal.mem",
    parameter string       TILE_FILE    = "mem/tiles.mem"
) (
    input  logic        clk,
    input  logic        btnC,
    input  logic [1:0]  sw,
    input  logic        RsRx,
    output logic        RsTx,
    output logic [6:0]  seg,
    output logic        dp,
    output logic [3:0]  an,
    output logic [15:0] led
);
    // 2-FF ASYNC_REG synchronisers for pushbutton reset and slide switches
    (* ASYNC_REG = "TRUE" *) logic [1:0] rst_sync = 2'b11;
    (* ASYNC_REG = "TRUE" *) logic [1:0] sw0_sync = 2'b00;
    (* ASYNC_REG = "TRUE" *) logic [1:0] sw1_sync = 2'b00;

    always_ff @(posedge clk) begin
        rst_sync <= {rst_sync[0], btnC};
        sw0_sync <= {sw0_sync[0], sw[0]};
        sw1_sync <= {sw1_sync[0], sw[1]};
    end

    logic rst, sw_loopback, sw_show_cmds;
    assign rst          = rst_sync[1];
    assign sw_loopback  = sw0_sync[1]; // sw[0]=1: hardware UART loopback
    assign sw_show_cmds = sw1_sync[1]; // sw[1]=0: frames, sw[1]=1: cmds

    // ---- UART RX -> RX FIFO -------------------------------------------------
    logic       rx_byte_valid, rx_framing_err;
    logic [7:0] rx_byte_data;

    uart_rx #(.CLK_FREQ(CLK_FREQ), .BAUD_RATE(BAUD_RATE)) u_uart_rx (
        .clk         (clk),
        .rst         (rst),
        .rx          (RsRx),
        .m_valid     (rx_byte_valid),
        .m_data      (rx_byte_data),
        .framing_err (rx_framing_err)
    );

    logic       rx_fifo_s_ready, rx_fifo_m_valid, rx_fifo_m_ready, rx_fifo_ovf;
    logic [7:0] rx_fifo_m_data;
    logic [6:0] rx_fifo_count;

    sync_fifo #(.WIDTH(8), .DEPTH(64)) u_rx_fifo (
        .clk      (clk),
        .rst      (rst),
        .s_valid  (rx_byte_valid),
        .s_ready  (rx_fifo_s_ready),
        .s_data   (rx_byte_data),
        .m_valid  (rx_fifo_m_valid),
        .m_ready  (rx_fifo_m_ready),
        .m_data   (rx_fifo_m_data),
        .count    (rx_fifo_count),
        .overflow (rx_fifo_ovf)
    );

    // ---- Command Framer -----------------------------------------------------
    logic framer_s_valid, framer_s_ready, cmd_valid, cmd_ready, framer_timeout;
    cmd_t cmd_bus;

    cmd_framer #(.TIMEOUT_CLKS(TIMEOUT_CLKS)) u_cmd_framer (
        .clk         (clk),
        .rst         (rst),
        .s_valid     (framer_s_valid),
        .s_ready     (framer_s_ready),
        .s_data      (rx_fifo_m_data),
        .m_valid     (cmd_valid),
        .m_ready     (cmd_ready),
        .m_cmd       (cmd_bus),
        .timeout_err (framer_timeout)
    );

    // ---- Rasteriser Core + Dual-BRAM Memory ---------------------------------
    logic        core_tx_valid, core_tx_ready;
    logic [7:0]  core_tx_data;
    logic        fb_wr_en, fb_wr_front;
    logic [11:0] fb_wr_addr, fb_rd_addr;
    logic [3:0]  fb_wr_data, fb_rd_back_q, fb_rd_front_q;
    logic        tile_wr_en;
    logic [7:0]  tile_wr_addr, tile_wr_data, tile_rd_addr, tile_rd_q;
    logic [10:0] font_addr;
    logic [4:0]  font_q;
    logic [7:0]  dec_addr, tile_rom_addr;
    logic [23:0] dec_q;
    logic [3:0]  tile_rom_q;
    logic [15:0] frames, cmds;
    logic [7:0]  last_op;
    logic        dbl, core_err;

    raster_core u_raster_core (
        .clk           (clk),
        .rst           (rst),
        .s_cmd_valid   (cmd_valid),
        .s_cmd_ready   (cmd_ready),
        .s_cmd         (cmd_bus),
        .m_tx_valid    (core_tx_valid),
        .m_tx_ready    (core_tx_ready),
        .m_tx_data     (core_tx_data),
        .fb_wr_en      (fb_wr_en),
        .fb_wr_front   (fb_wr_front),
        .fb_wr_addr    (fb_wr_addr),
        .fb_wr_data    (fb_wr_data),
        .fb_rd_addr    (fb_rd_addr),
        .fb_rd_back_q  (fb_rd_back_q),
        .fb_rd_front_q (fb_rd_front_q),
        .tile_wr_en    (tile_wr_en),
        .tile_wr_addr  (tile_wr_addr),
        .tile_wr_data  (tile_wr_data),
        .tile_rd_addr  (tile_rd_addr),
        .tile_rd_q     (tile_rd_q),
        .font_addr     (font_addr),
        .font_q        (font_q),
        .dec_addr      (dec_addr),
        .dec_q         (dec_q),
        .tile_rom_addr (tile_rom_addr),
        .tile_rom_q    (tile_rom_q),
        .frames        (frames),
        .cmds          (cmds),
        .last_op       (last_op),
        .dbl           (dbl),
        .err           (core_err)
    );

    fb_mem #(
        .FONT_FILE (FONT_FILE),
        .DEC_FILE  (DEC_FILE),
        .TILE_FILE (TILE_FILE)
    ) u_fb_mem (
        .clk           (clk),
        .fb_wr_en      (fb_wr_en),
        .fb_wr_front   (fb_wr_front),
        .fb_wr_addr    (fb_wr_addr),
        .fb_wr_data    (fb_wr_data),
        .fb_rd_addr    (fb_rd_addr),
        .fb_rd_back_q  (fb_rd_back_q),
        .fb_rd_front_q (fb_rd_front_q),
        .tile_wr_en    (tile_wr_en),
        .tile_wr_addr  (tile_wr_addr),
        .tile_wr_data  (tile_wr_data),
        .tile_rd_addr  (tile_rd_addr),
        .tile_rd_q     (tile_rd_q),
        .font_addr     (font_addr),
        .font_q        (font_q),
        .dec_addr      (dec_addr),
        .dec_q         (dec_q),
        .tile_rom_addr (tile_rom_addr),
        .tile_rom_q    (tile_rom_q)
    );

    // ---- Loopback Mux -> TX FIFO -> UART TX ---------------------------------
    logic       tx_fifo_s_valid, tx_fifo_s_ready, tx_fifo_m_valid, tx_fifo_m_ready, tx_fifo_ovf;
    logic [7:0] tx_fifo_s_data, tx_fifo_m_data;
    logic [6:0] tx_fifo_count;
    logic       uart_tx_busy;

    assign framer_s_valid  = sw_loopback ? 1'b0            : rx_fifo_m_valid;
    assign rx_fifo_m_ready = sw_loopback ? tx_fifo_s_ready : framer_s_ready;
    assign tx_fifo_s_valid = sw_loopback ? rx_fifo_m_valid : core_tx_valid;
    assign tx_fifo_s_data  = sw_loopback ? rx_fifo_m_data  : core_tx_data;
    assign core_tx_ready   = sw_loopback ? 1'b0            : tx_fifo_s_ready;

    sync_fifo #(.WIDTH(8), .DEPTH(64)) u_tx_fifo (
        .clk      (clk),
        .rst      (rst),
        .s_valid  (tx_fifo_s_valid),
        .s_ready  (tx_fifo_s_ready),
        .s_data   (tx_fifo_s_data),
        .m_valid  (tx_fifo_m_valid),
        .m_ready  (tx_fifo_m_ready),
        .m_data   (tx_fifo_m_data),
        .count    (tx_fifo_count),
        .overflow (tx_fifo_ovf)
    );

    uart_tx #(.CLK_FREQ(CLK_FREQ), .BAUD_RATE(BAUD_RATE)) u_uart_tx (
        .clk     (clk),
        .rst     (rst),
        .s_valid (tx_fifo_m_valid),
        .s_ready (tx_fifo_m_ready),
        .s_data  (tx_fifo_m_data),
        .tx      (RsTx),
        .busy    (uart_tx_busy)
    );

    // ---- Sticky Diagnostic Flags & 7-Segment Telemetry ----------------------
    logic err_framing_r = 1'b0, err_timeout_r = 1'b0;
    logic err_rx_ovf_r  = 1'b0, err_tx_ovf_r  = 1'b0;

    always_ff @(posedge clk) begin
        if (rst) begin
            err_framing_r <= 1'b0;
            err_timeout_r <= 1'b0;
            err_rx_ovf_r  <= 1'b0;
            err_tx_ovf_r  <= 1'b0;
        end else begin
            if (rx_framing_err) err_framing_r <= 1'b1;
            if (framer_timeout) err_timeout_r <= 1'b1;
            if (rx_fifo_ovf)    err_rx_ovf_r  <= 1'b1;
            if (tx_fifo_ovf)    err_tx_ovf_r  <= 1'b1;
        end
    end

    generate
        if (WITH_SEG7) begin : g_seg7
            seg7_hex u_seg (
                .clk   (clk),
                .rst   (rst),
                .value (sw_show_cmds ? cmds : frames),
                .seg   (seg),
                .an    (an)
            );
        end else begin : g_noseg7
            assign seg = 7'h7F;
            assign an  = 4'hF;
        end
    endgenerate

    assign dp  = 1'b1;
    assign led = {
        dbl,           // [15] double-buffered mode
        ~cmd_ready,    // [14] rasteriser busy
        sw_loopback,   // [13] hardware loopback active
        core_err,      // [12] bad checksum / unknown op / invalid tile addr
        err_timeout_r, // [11] framer watchdog timeout
        err_framing_r, // [10] UART stop-bit framing error
        err_rx_ovf_r,  // [9]  RX FIFO overflow
        err_tx_ovf_r,  // [8]  TX FIFO overflow
        last_op        // [7:0] last executed opcode
    };
endmodule