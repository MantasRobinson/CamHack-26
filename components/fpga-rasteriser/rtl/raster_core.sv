`timescale 1ns / 1ps

module raster_core
    import oos8_pkg::*;
(
    input  logic        clk,
    input  logic        rst,
    // Command stream from cmd_framer
    input  logic        s_cmd_valid,
    output logic        s_cmd_ready,
    input  cmd_t        s_cmd,
    // Byte stream into tx_fifo
    output logic        m_tx_valid,
    input  logic        m_tx_ready,
    output logic [7:0]  m_tx_data,
    // Memory interface (fb_mem)
    output logic        fb_wr_en,
    output logic        fb_wr_front,
    output logic [11:0] fb_wr_addr,
    output logic [3:0]  fb_wr_data,
    output logic [11:0] fb_rd_addr,
    input  logic [3:0]  fb_rd_back_q,
    input  logic [3:0]  fb_rd_front_q,
    output logic        tile_wr_en,
    output logic [7:0]  tile_wr_addr,
    output logic [7:0]  tile_wr_data,
    output logic [7:0]  tile_rd_addr,
    input  logic [7:0]  tile_rd_q,
    output logic [10:0] font_addr,
    input  logic [4:0]  font_q,
    output logic [7:0]  dec_addr,
    input  logic [23:0] dec_q,
    output logic [7:0]  tile_rom_addr,
    input  logic [3:0]  tile_rom_q,
    // Telemetry
    output logic [15:0] frames,
    output logic [15:0] cmds,
    output logic [7:0]  last_op,
    output logic        dbl,
    output logic        err
);
    typedef enum logic [5:0] {
        S_IDLE,
        S_DISPATCH,
        S_CLEAR,
        S_RECT,
        S_CHAR_RD,
        S_CHAR,
        S_LINE,
        S_PUTC,
        S_PUTC_CHK,
        S_PUTC_ERASE,
        S_PUTC_DRAW,
        S_PUTC_ADV,
        S_PUTC_POST,
        S_SCROLL_WAIT,
        S_SCROLL_RUN,
        S_SCROLL_ZERO,
        S_FLIP_WAIT,
        S_FLIP_RUN,
        S_PUTN_LOAD,
        S_PUTN_NEXT,
        S_PUTN_STEP,
        S_TILE_RD,
        S_TILE_GO,
        S_TFILL_RD,
        S_TFILL_LAT,
        S_TFILL,
        S_TFILL_STEP,
        S_TDUMP_RD,
        S_TDUMP_SEND,
        S_TDUMP_NEXT,
        S_DUMP_HI,
        S_DUMP_LO,
        S_DUMP_PACK,
        S_DUMP_NEXT,
        S_ACK,
        S_ACK_SEND,
        S_ACK_NEXT,
        S_TX_PUSH
    } state_e;

    state_e st         = S_IDLE;
    state_e ret        = S_IDLE;
    state_e scroll_ret = S_IDLE;
    state_e putc_ret   = S_IDLE;
    state_e tx_ret     = S_IDLE;

    cmd_t        cmd_r      = '0;
    logic [3:0]  fg         = 4'd14;
    logic [7:0]  cx         = 8'd0;
    logic [7:0]  cy         = 8'd0;
    logic [11:0] i          = 12'd0;
    logic [3:0]  hold       = 4'd0;
    logic [7:0]  ack_status = 8'd0;
    logic [7:0]  tx_byte    = 8'd0;
    logic [7:0]  pc_code    = 8'd0;
    logic [1:0]  ack_n      = 2'd0;
    logic [1:0]  pn_idx     = 2'd0;
    logic [23:0] pn_digits  = 24'd0;

    // Rectangle fill (unsigned 10-bit; exclusive ends)
    logic [9:0] rx0 = 10'd0, rx1 = 10'd0, ry1 = 10'd0, xx = 10'd0, yy = 10'd0;
    logic [3:0] rc  = 4'd0;

    // Character blit (5x7 glyph)
    logic [9:0] chx    = 10'd0, chy = 10'd0;
    logic [7:0] chcode = 8'd0;
    logic [3:0] chc    = 4'd0;
    logic [2:0] r      = 3'd0, col = 3'd0;

    // Bresenham line datapath (multiplier-free signed 13-bit)
    logic signed [12:0] lx = 13'sd0, ly = 13'sd0, lx1 = 13'sd0, ly1 = 13'sd0;
    logic signed [12:0] ldx = 13'sd0, ldy = 13'sd0, lsx = 13'sd0, lsy = 13'sd0, lerr = 13'sd0;
    logic [3:0]         lc = 4'd0;

    // Tile fill state
    logic [4:0] tc = 5'd0, tf_cend = 5'd0;
    logic [3:0] tr = 4'd0, tf_rend = 4'd0, tf_c0 = 4'd0;
    logic [7:0] tf_val   = 8'd0;
    logic [3:0] tf_color = 4'd0;

    assign s_cmd_ready  = (st == S_IDLE);
    assign m_tx_valid   = (st == S_TX_PUSH);
    assign m_tx_data    = tx_byte;
    assign tile_rd_addr = i[7:0];
    assign font_addr    = {chcode, 3'b000} - {3'b000, chcode} + {8'd0, r};
    assign dec_addr     = cmd_r.a;

    logic signed [13:0] e2;
    logic signed [12:0] sa, sb, sc, sd, adx, ady;
    logic [7:0]         pn_digit;
    logic               tile_ok;
    logic [7:0]         tidx;
    logic [9:0]         tile_ax, tile_ay, tf_x, tf_y;
    logic [8:0]         tf_ce, tf_re;
    logic [9:0]         px_ch, py_ch;

    always_comb begin
        e2       = {lerr, 1'b0};
        sa       = $signed({5'd0, cmd_r.a});
        sb       = $signed({5'd0, cmd_r.b});
        sc       = $signed({5'd0, cmd_r.c});
        sd       = $signed({5'd0, cmd_r.d});
        adx      = (sc > sa) ? (sc - sa) : (sa - sc);
        ady      = (sd > sb) ? (sd - sb) : (sb - sd);
        pn_digit = (pn_idx == 2'd0) ? pn_digits[23:16] :
                   (pn_idx == 2'd1) ? pn_digits[15:8]  : pn_digits[7:0];
        tile_ok  = (cmd_r.a >= 8'h30);
        tidx     = cmd_r.a - 8'h30;
        tile_ax  = {4'd0, tidx[3:0], 2'b00};
        tile_ay  = {4'd0, tidx[7:4], 2'b00};
        tf_x     = {4'd0, tc[3:0],   2'b00};
        tf_y     = {4'd0, tr[3:0],   2'b00};
        tf_ce    = {5'd0, tidx[3:0]} + {1'b0, cmd_r.b};
        tf_re    = {5'd0, tidx[7:4]} + {1'b0, cmd_r.c};
        px_ch    = chx + {7'd0, col};
        py_ch    = chy + {7'd0, r};
    end

    always_ff @(posedge clk) begin
        fb_wr_en   <= 1'b0;
        tile_wr_en <= 1'b0;

        if (rst) begin
            st            <= S_IDLE;
            ret           <= S_IDLE;
            scroll_ret    <= S_IDLE;
            putc_ret      <= S_IDLE;
            tx_ret        <= S_IDLE;
            cmd_r         <= '0;
            dbl           <= 1'b1;
            fg            <= 4'd14;
            cx            <= 8'd0;
            cy            <= 8'd0;
            i             <= 12'd0;
            fb_wr_front   <= 1'b0;
            fb_wr_addr    <= 12'd0;
            fb_wr_data    <= 4'd0;
            fb_rd_addr    <= 12'd0;
            tile_wr_addr  <= 8'd0;
            tile_wr_data  <= 8'd0;
            tile_rom_addr <= 8'd0;
            frames        <= 16'd0;
            cmds          <= 16'd0;
            last_op       <= 8'd0;
            err           <= 1'b0;
        end else begin
            case (st)
                S_IDLE: begin
                    if (s_cmd_valid) begin
                        cmd_r <= s_cmd;
                        st    <= S_DISPATCH;
                    end
                end

                S_DISPATCH: begin
                    cmds       <= cmds + 16'd1;
                    last_op    <= cmd_r.op;
                    ack_status <= ST_OK;
                    if (cmd_r.bad) begin
                        ack_status <= ST_BAD_CSUM;
                        err        <= 1'b1;
                        st         <= S_ACK;
                    end else case (cmd_r.op)
                        OP_NOP: st <= S_ACK;

                        OP_CLEAR: begin
                            i  <= 12'd0;
                            cx <= 8'd0;
                            cy <= 8'd0;
                            st <= S_CLEAR;
                        end

                        OP_PIXEL: begin
                            if (cmd_r.a < 8'd64 && cmd_r.b < 8'd52) begin
                                fb_wr_en    <= 1'b1;
                                fb_wr_addr  <= {cmd_r.b[5:0], cmd_r.a[5:0]};
                                fb_wr_data  <= cmd_r.c[3:0];
                                fb_wr_front <= ~dbl;
                            end
                            st <= S_ACK;
                        end

                        OP_LINE: begin
                            lx   <= sa;
                            ly   <= sb;
                            lx1  <= sc;
                            ly1  <= sd;
                            lc   <= cmd_r.e[3:0];
                            ldx  <= adx;
                            ldy  <= -ady;
                            lsx  <= (sa < sc) ? 13'sd1 : -13'sd1;
                            lsy  <= (sb < sd) ? 13'sd1 : -13'sd1;
                            lerr <= adx - ady;
                            st   <= S_LINE;
                        end

                        OP_RECT: begin
                            rx0 <= {2'd0, cmd_r.a};
                            rx1 <= {2'd0, cmd_r.a} + {2'd0, cmd_r.c};
                            ry1 <= {2'd0, cmd_r.b} + {2'd0, cmd_r.d};
                            xx  <= {2'd0, cmd_r.a};
                            yy  <= {2'd0, cmd_r.b};
                            rc  <= cmd_r.e[3:0];
                            ret <= S_ACK;
                            st  <= (cmd_r.c == 8'd0 || cmd_r.d == 8'd0) ? S_ACK : S_RECT;
                        end

                        OP_CHAR: begin
                            chx    <= {2'd0, cmd_r.a};
                            chy    <= {2'd0, cmd_r.b};
                            chcode <= cmd_r.c;
                            chc    <= cmd_r.d[3:0];
                            r      <= 3'd0;
                            col    <= 3'd0;
                            ret    <= S_ACK;
                            st     <= S_CHAR_RD;
                        end

                        OP_PUTC: begin
                            pc_code  <= cmd_r.a;
                            putc_ret <= S_ACK;
                            st       <= S_PUTC;
                        end

                        OP_PUTN: begin
                            pn_idx <= 2'd0;
                            st     <= S_PUTN_LOAD;
                        end

                        OP_COLOR: begin
                            fg <= cmd_r.a[3:0];
                            st <= S_ACK;
                        end

                        OP_CURSOR: begin
                            cx <= cmd_r.a;
                            cy <= cmd_r.b;
                            st <= S_ACK;
                        end

                        OP_FLIP: begin
                            i          <= 12'd0;
                            fb_rd_addr <= 12'd0;
                            st         <= S_FLIP_WAIT;
                        end

                        OP_TILE: begin
                            if (!tile_ok) begin
                                ack_status <= ST_BAD_TILE;
                                err        <= 1'b1;
                                st         <= S_ACK;
                            end else begin
                                tile_wr_en    <= 1'b1;
                                tile_wr_addr  <= tidx;
                                tile_wr_data  <= cmd_r.b;
                                tile_rom_addr <= cmd_r.b;
                                st            <= S_TILE_RD;
                            end
                        end

                        OP_TFILL: begin
                            if (!tile_ok) begin
                                ack_status <= ST_BAD_TILE;
                                err        <= 1'b1;
                                st         <= S_ACK;
                            end else begin
                                tc            <= {1'b0, tidx[3:0]};
                                tr            <= tidx[7:4];
                                tf_c0         <= tidx[3:0];
                                tf_cend       <= (tf_ce > 9'd16) ? 5'd16 : tf_ce[4:0];
                                tf_rend       <= (tf_re > 9'd13) ? 4'd13 : tf_re[3:0];
                                tf_val        <= cmd_r.d;
                                tile_rom_addr <= cmd_r.d;
                                st            <= S_TFILL_RD;
                            end
                        end

                        OP_TDUMP: begin
                            i  <= 12'd0;
                            st <= S_TDUMP_RD;
                        end

                        OP_SETMODE: begin
                            dbl <= cmd_r.a[0];
                            st  <= S_ACK;
                        end

                        OP_DUMP: begin
                            i          <= 12'd0;
                            fb_rd_addr <= 12'd0;
                            st         <= S_DUMP_HI;
                        end

                        default: begin
                            ack_status <= ST_BAD_OP;
                            err        <= 1'b1;
                            st         <= S_ACK;
                        end
                    endcase
                end

                // ---- CLEAR (1 px/cycle) -------------------------------------
                S_CLEAR: begin
                    fb_wr_en    <= 1'b1;
                    fb_wr_addr  <= i;
                    fb_wr_data  <= cmd_r.a[3:0];
                    fb_wr_front <= ~dbl;
                    if (i == 12'(NPIX - 1)) st <= S_ACK;
                    i <= i + 12'd1;
                end

                // ---- RECT (1 px/cycle) --------------------------------------
                S_RECT: begin
                    if (xx < 10'd64 && yy < 10'd52) begin
                        fb_wr_en    <= 1'b1;
                        fb_wr_addr  <= {yy[5:0], xx[5:0]};
                        fb_wr_data  <= rc;
                        fb_wr_front <= ~dbl;
                    end
                    if (xx + 10'd1 == rx1) begin
                        xx <= rx0;
                        if (yy + 10'd1 == ry1) st <= ret;
                        else                   yy <= yy + 10'd1;
                    end else begin
                        xx <= xx + 10'd1;
                    end
                end

                // ---- CHAR (1-cycle BRAM row fetch + 5 px/row) ---------------
                S_CHAR_RD: st <= S_CHAR;

                S_CHAR: begin
                    if (font_q[3'd4 - col] && px_ch < 10'd64 && py_ch < 10'd52) begin
                        fb_wr_en    <= 1'b1;
                        fb_wr_addr  <= {py_ch[5:0], px_ch[5:0]};
                        fb_wr_data  <= chc;
                        fb_wr_front <= ~dbl;
                    end
                    if (col == 3'd4) begin
                        col <= 3'd0;
                        if (r == 3'd6) begin
                            st <= ret;
                        end else begin
                            r  <= r + 3'd1;
                            st <= S_CHAR_RD;
                        end
                    end else begin
                        col <= col + 3'd1;
                    end
                end

                // ---- LINE (Bresenham, 1 px/cycle) ---------------------------
                S_LINE: begin
                    if (lx >= 13'sd0 && lx < 13'sd64 && ly >= 13'sd0 && ly < 13'sd52) begin
                        fb_wr_en    <= 1'b1;
                        fb_wr_addr  <= {ly[5:0], lx[5:0]};
                        fb_wr_data  <= lc;
                        fb_wr_front <= ~dbl;
                    end
                    if (lx == lx1 && ly == ly1) begin
                        st <= S_ACK;
                    end else begin
                        lerr <= lerr + ((e2 >= ldy) ? ldy : 13'sd0)
                                     + ((e2 <= ldx) ? ldx : 13'sd0);
                        if (e2 >= ldy) lx <= lx + lsx;
                        if (e2 <= ldx) ly <= ly + lsy;
                    end
                end

                // ---- PUTC (10x6 terminal with wrap & 8-row scroll) ----------
                S_PUTC: begin
                    if (pc_code == 8'd10) begin
                        cx <= 8'd0;
                        cy <= cy + 8'd8;
                        st <= S_PUTC_POST;
                    end else begin
                        if (cx > 8'd59) begin
                            cx <= 8'd0;
                            cy <= cy + 8'd8;
                        end
                        st <= S_PUTC_CHK;
                    end
                end

                S_PUTC_CHK: begin
                    if (cy > 8'd45) begin
                        scroll_ret <= S_PUTC_ERASE;
                        i          <= 12'd0;
                        fb_rd_addr <= 12'd512;
                        st         <= S_SCROLL_WAIT;
                    end else begin
                        st <= S_PUTC_ERASE;
                    end
                end

                S_PUTC_ERASE: begin
                    rx0 <= {2'd0, cx};
                    rx1 <= {2'd0, cx} + 10'd6;
                    ry1 <= {2'd0, cy} + 10'd8;
                    xx  <= {2'd0, cx};
                    yy  <= {2'd0, cy};
                    rc  <= 4'd0;
                    ret <= S_PUTC_DRAW;
                    st  <= S_RECT;
                end

                S_PUTC_DRAW: begin
                    chx    <= {2'd0, cx};
                    chy    <= {2'd0, cy};
                    chcode <= pc_code;
                    chc    <= fg;
                    r      <= 3'd0;
                    col    <= 3'd0;
                    ret    <= S_PUTC_ADV;
                    st     <= S_CHAR_RD;
                end

                S_PUTC_ADV: begin
                    cx <= cx + 8'd6;
                    st <= S_PUTC_POST;
                end

                S_PUTC_POST: begin
                    if (cy > 8'd45) begin
                        scroll_ret <= putc_ret;
                        i          <= 12'd0;
                        fb_rd_addr <= 12'd512;
                        st         <= S_SCROLL_WAIT;
                    end else begin
                        st <= putc_ret;
                    end
                end

                // ---- SCROLL (pipelined 1 px/cycle shift up 8 rows) ----------
                S_SCROLL_WAIT: begin
                    fb_rd_addr <= 12'd513;
                    st         <= S_SCROLL_RUN;
                end

                S_SCROLL_RUN: begin
                    fb_wr_en    <= 1'b1;
                    fb_wr_addr  <= i;
                    fb_wr_front <= ~dbl;
                    fb_wr_data  <= dbl ? fb_rd_back_q : fb_rd_front_q;
                    i           <= i + 12'd1;
                    if (i == 12'(NPIX - 513)) begin
                        st <= S_SCROLL_ZERO;
                    end else if (fb_rd_addr < 12'(NPIX - 1)) begin
                        fb_rd_addr <= fb_rd_addr + 12'd1;
                    end
                end

                S_SCROLL_ZERO: begin
                    fb_wr_en    <= 1'b1;
                    fb_wr_addr  <= i;
                    fb_wr_data  <= 4'd0;
                    fb_wr_front <= ~dbl;
                    if (i == 12'(NPIX - 1)) begin
                        cy <= cy - 8'd8;
                        st <= scroll_ret;
                    end
                    i <= i + 12'd1;
                end

                // ---- FLIP (pipelined 1 px/cycle back -> front) --------------
                S_FLIP_WAIT: begin
                    fb_rd_addr <= 12'd1;
                    st         <= S_FLIP_RUN;
                end

                S_FLIP_RUN: begin
                    fb_wr_en    <= 1'b1;
                    fb_wr_addr  <= i;
                    fb_wr_data  <= fb_rd_back_q;
                    fb_wr_front <= 1'b1;
                    if (i == 12'(NPIX - 1)) begin
                        frames <= frames + 16'd1;
                        st     <= S_ACK;
                    end else begin
                        i <= i + 12'd1;
                        if (fb_rd_addr < 12'(NPIX - 1))
                            fb_rd_addr <= fb_rd_addr + 12'd1;
                    end
                end

                // ---- PUTN (decimal ROM -> PUTC) -----------------------------
                S_PUTN_LOAD: begin
                    pn_digits <= dec_q;
                    st        <= S_PUTN_NEXT;
                end

                S_PUTN_NEXT: begin
                    if (pn_idx == 2'd3 || pn_digit == 8'd0) begin
                        st <= S_ACK;
                    end else begin
                        pc_code  <= pn_digit;
                        putc_ret <= S_PUTN_STEP;
                        st       <= S_PUTC;
                    end
                end

                S_PUTN_STEP: begin
                    pn_idx <= pn_idx + 2'd1;
                    st     <= S_PUTN_NEXT;
                end

                // ---- TILE / TFILL -------------------------------------------
                S_TILE_RD: st <= S_TILE_GO;

                S_TILE_GO: begin
                    rx0 <= tile_ax;
                    rx1 <= tile_ax + 10'd4;
                    ry1 <= tile_ay + 10'd4;
                    xx  <= tile_ax;
                    yy  <= tile_ay;
                    rc  <= tile_rom_q;
                    ret <= S_ACK;
                    st  <= S_RECT;
                end

                S_TFILL_RD:  st <= S_TFILL_LAT;
                S_TFILL_LAT: begin
                    tf_color <= tile_rom_q;
                    st       <= S_TFILL;
                end

                S_TFILL: begin
                    if (tr >= tf_rend) begin
                        st <= S_ACK;
                    end else if (tc >= tf_cend) begin
                        tc <= {1'b0, tf_c0};
                        tr <= tr + 4'd1;
                    end else begin
                        tile_wr_en   <= 1'b1;
                        tile_wr_addr <= {tr[3:0], tc[3:0]};
                        tile_wr_data <= tf_val;
                        rx0          <= tf_x;
                        rx1          <= tf_x + 10'd4;
                        ry1          <= tf_y + 10'd4;
                        xx           <= tf_x;
                        yy           <= tf_y;
                        rc           <= tf_color;
                        ret          <= S_TFILL_STEP;
                        st           <= S_RECT;
                    end
                end

                S_TFILL_STEP: begin
                    tc <= tc + 5'd1;
                    st <= S_TFILL;
                end

                // ---- TDUMP (208 bytes, no ACK) ------------------------------
                S_TDUMP_RD: st <= S_TDUMP_SEND;

                S_TDUMP_SEND: begin
                    tx_byte <= tile_rd_q;
                    tx_ret  <= S_TDUMP_NEXT;
                    st      <= S_TX_PUSH;
                end

                S_TDUMP_NEXT: begin
                    if (i == 12'(NTILES - 1)) begin
                        st <= S_IDLE;
                    end else begin
                        i  <= i + 12'd1;
                        st <= S_TDUMP_RD;
                    end
                end

                // ---- DUMP (1664 packed pixel bytes, no ACK) -----------------
                S_DUMP_HI: begin
                    fb_rd_addr <= i + 12'd1;
                    st         <= S_DUMP_LO;
                end

                S_DUMP_LO: begin
                    hold <= fb_rd_front_q;
                    st   <= S_DUMP_PACK;
                end

                S_DUMP_PACK: begin
                    tx_byte <= {hold, fb_rd_front_q};
                    tx_ret  <= S_DUMP_NEXT;
                    st      <= S_TX_PUSH;
                end

                S_DUMP_NEXT: begin
                    if (i == 12'(NPIX - 2)) begin
                        st <= S_IDLE;
                    end else begin
                        i          <= i + 12'd2;
                        fb_rd_addr <= i + 12'd2;
                        st         <= S_DUMP_HI;
                    end
                end

                // ---- ACK (0x5A, op, status) ---------------------------------
                S_ACK: begin
                    ack_n <= 2'd0;
                    st    <= S_ACK_SEND;
                end

                S_ACK_SEND: begin
                    tx_byte <= (ack_n == 2'd0) ? ACK_SYNC :
                               (ack_n == 2'd1) ? cmd_r.op : ack_status;
                    tx_ret  <= S_ACK_NEXT;
                    st      <= S_TX_PUSH;
                end

                S_ACK_NEXT: begin
                    if (ack_n == 2'd2) st <= S_IDLE;
                    else begin
                        ack_n <= ack_n + 2'd1;
                        st    <= S_ACK_SEND;
                    end
                end

                S_TX_PUSH: begin
                    if (m_tx_ready) st <= tx_ret;
                end

                default: st <= S_IDLE;
            endcase
        end
    end
endmodule