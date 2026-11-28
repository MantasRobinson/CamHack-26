// OoS-8 GPU core: executes one command at a time into 64x52, 4-bit-per-pixel framebuffers.
//
// Same command set and behaviour as GpuEmulator (components/gpu_sheets/src/gpu_sheets/gpu.py):
//   0x00 NOP | 0x01 CLEAR c | 0x02 PIXEL x y c | 0x03 LINE x0 y0 x1 y1 c | 0x04 RECT x y w h c
//   0x05 CHAR x y code c | 0x06 PUTC code | 0x07 PUTN v | 0x08 COLOR c | 0x09 CURSOR x y
//   0x0A FLIP | 0x0B TILE addr v | 0x0C TFILL addr w h v | 0x0D TDUMP (208 bytes, no ack)
//   0x0E SETMODE m (1 = double buffered) | 0x0F DUMP (1664 bytes, no ack)
// Every other command is acknowledged with 0x5A, opcode, status
// (0 ok, 1 unknown op, 2 bad checksum, 3 tile address not in 0x30..0xFF).
//
// Memories (block RAM):
//   back   drawn into when double buffered
//   front  the presented picture (drawn into directly when single buffered); DUMP reads it
//   disp   a mirror of front with its own read port for the VGA scan-out
// Copy loops (FLIP, scroll, DUMP) take 3 cycles per pixel: set address, wait, use data.
//
// Tile map (distributed RAM): 208 bytes at CPU addresses 0x30..0xFF, 16 x 13 tiles of 4x4 pixels.
// Tile index = address - 0x30: bits [7:4] = row 0..12, [3:0] = column. TILE/TFILL store the byte
// and paint the tile with the colour from tiles.mem (via the RECT engine), into the same target
// as other drawing. Pixel addresses are 12 bits: y*64 + x, y < 52.

module gpu_core (
    input  wire        clk,
    input  wire        rst,
    input  wire        cmd_valid,
    input  wire        cmd_bad,         // checksum failed: acknowledge with status 2, don't execute
    input  wire [7:0]  cmd_op, cmd_a, cmd_b, cmd_c, cmd_d, cmd_e,
    output wire        ready,
    output reg         tx_start,
    output reg  [7:0]  tx_data,
    input  wire        tx_busy,
    input  wire [11:0] vga_addr,
    output reg  [3:0]  vga_q,
    output reg  [15:0] frames,
    output reg  [15:0] cmds,
    output reg  [7:0]  last_op,
    output reg         dbl,             // 1 = double buffered (SYNC), 0 = single (ASYNC)
    output reg         err
);
    localparam W = 64, H = 52, NPIX = 3328, NTILES = 208;

    // ---- framebuffers ---------------------------------------------------------------
    reg [3:0] back_mem  [0:NPIX-1];
    reg [3:0] front_mem [0:NPIX-1];
    reg [3:0] disp_mem  [0:NPIX-1];
    integer k;
    initial for (k = 0; k < NPIX; k = k + 1) begin
        back_mem[k] = 4'd0; front_mem[k] = 4'd0; disp_mem[k] = 4'd0;
    end

    reg        wr_en = 1'b0, wr_front = 1'b0;
    reg [11:0] wr_addr = 12'd0;
    reg [3:0]  wr_data = 4'd0;
    reg [11:0] rd_addr = 12'd0;
    reg [3:0]  rd_back_q = 4'd0, rd_front_q = 4'd0;

    always @(posedge clk) begin
        if (wr_en && wr_front)  front_mem[wr_addr] <= wr_data;
        if (wr_en && !wr_front) back_mem[wr_addr]  <= wr_data;
        rd_back_q  <= back_mem[rd_addr];
        rd_front_q <= front_mem[rd_addr];
    end
    always @(posedge clk) begin
        if (wr_en && wr_front) disp_mem[wr_addr] <= wr_data;
        vga_q <= disp_mem[vga_addr];
    end

    // ---- ROMs: 5x7 font (bit 4 = leftmost pixel) and byte -> ASCII decimal digits -------
    reg [4:0]  font_rom [0:256*7-1];
    reg [23:0] dec_rom  [0:255];
    reg [3:0]  tile_rom [0:255];             // tile byte -> palette colour
    initial begin
        $readmemb("font.mem", font_rom);
        $readmemh("decimal.mem", dec_rom);
        $readmemh("tiles.mem", tile_rom);
    end

    // ---- tile map: 16 x 13 tile bytes --------------------------------------------------
    reg [7:0] tile_mem [0:NTILES-1];
    initial for (k = 0; k < NTILES; k = k + 1) tile_mem[k] = 8'd0;

    // ---- state ------------------------------------------------------------------------
    localparam S_IDLE = 6'd0, S_DISPATCH = 6'd1, S_CLEAR = 6'd2, S_RECT = 6'd3, S_CHAR = 6'd4,
               S_LINE = 6'd5, S_PUTC = 6'd6, S_PUTC_CHK = 6'd7, S_PUTC_ERASE = 6'd8,
               S_PUTC_DRAW = 6'd9, S_PUTC_ADV = 6'd10, S_PUTC_POST = 6'd11,
               S_SCROLL_RD = 6'd12, S_SCROLL_WAIT = 6'd13, S_SCROLL_WR = 6'd14, S_SCROLL_ZERO = 6'd15,
               S_FLIP_RD = 6'd16, S_FLIP_WAIT = 6'd17, S_FLIP_WR = 6'd18,
               S_PUTN_NEXT = 6'd19, S_PUTN_STEP = 6'd20,
               S_DUMP_A = 6'd21, S_DUMP_B = 6'd22, S_DUMP_C = 6'd23, S_DUMP_D = 6'd24, S_DUMP_E = 6'd25,
               S_ACK = 6'd26, S_ACK_SEND = 6'd27, S_ACK_NEXT = 6'd28,
               S_TX_REQ = 6'd29, S_TX_W1 = 6'd30, S_TX_W2 = 6'd31,
               S_TFILL = 6'd32, S_TFILL_STEP = 6'd33, S_TDUMP_A = 6'd34, S_TDUMP_B = 6'd35;

    reg [5:0] st = S_IDLE, ret = S_IDLE, scroll_ret = S_IDLE, putc_ret = S_IDLE, tx_ret = S_IDLE;
    assign ready = (st == S_IDLE);

    reg [7:0]  op = 8'd0, a = 8'd0, b = 8'd0, c = 8'd0, d = 8'd0, e = 8'd0;
    reg        bad = 1'b0;
    reg [3:0]  fg = 4'd14;
    reg [7:0]  cx = 8'd0, cy = 8'd0;
    reg [11:0] i = 12'd0;
    reg [3:0]  hold = 4'd0;
    reg [7:0]  ack_status = 8'd0, tx_byte = 8'd0, pc_code = 8'd0;
    reg [1:0]  ack_n = 2'd0, pn_idx = 2'd0;
    reg [23:0] pn_digits = 24'd0;

    // rectangle fill (end coordinates exclusive)
    reg signed [10:0] rx0 = 0, rx1 = 0, ry1 = 0, xx = 0, yy = 0;
    reg [3:0]  rc = 4'd0;
    // character
    reg signed [10:0] chx = 0, chy = 0;
    reg [7:0]  chcode = 8'd0;
    reg [3:0]  chc = 4'd0;
    reg [2:0]  r = 3'd0, col = 3'd0;
    // line (Bresenham)
    reg signed [12:0] lx = 0, ly = 0, lx1 = 0, ly1 = 0, ldx = 0, ldy = 0, lsx = 0, lsy = 0, lerr = 0;
    reg [3:0]  lc = 4'd0;
    // tile fill: current tile (tc, tr), first column, exclusive ends (clipped to 16 x 13), byte
    reg [4:0]  tc = 5'd0, tf_cend = 5'd0;
    reg [3:0]  tr = 4'd0, tf_rend = 4'd0, tf_c0 = 4'd0;
    reg [7:0]  tf_val = 8'd0;

    initial begin
        tx_start = 1'b0; tx_data = 8'd0; frames = 16'd0; cmds = 16'd0; last_op = 8'd0;
        dbl = 1'b1; err = 1'b0; vga_q = 4'd0;
    end

    wire [10:0] font_idx = {chcode, 3'b000} - {3'b000, chcode} + {8'd0, r};   // code*7 + row
    wire [4:0]  frow     = font_rom[font_idx];
    wire signed [13:0] e2 = {lerr, 1'b0};
    wire signed [12:0] sa = {5'd0, a}, sb = {5'd0, b}, sc = {5'd0, c}, sd = {5'd0, d};
    wire signed [12:0] adx = (sc > sa) ? (sc - sa) : (sa - sc);
    wire signed [12:0] ady = (sd > sb) ? (sd - sb) : (sb - sd);
    wire [7:0] pn_digit = (pn_idx == 2'd0) ? pn_digits[23:16] :
                          (pn_idx == 2'd1) ? pn_digits[15:8] : pn_digits[7:0];
    // tile -> pixel position: index = addr - 0x30, x = col * 4, y = row * 4
    wire        tile_ok = (a >= 8'h30);                                 // in the tile map
    wire [7:0]  tidx    = a - 8'h30;                                    // row = [7:4], col = [3:0]
    wire [10:0] tile_ax = {5'd0, tidx[3:0], 2'b00};                     // TILE's own tile
    wire [10:0] tile_ay = {5'd0, tidx[7:4], 2'b00};
    wire [10:0] tf_x    = {5'd0, tc[3:0], 2'b00};                       // TFILL's current tile
    wire [10:0] tf_y    = {5'd0, tr[3:0], 2'b00};
    wire [8:0]  tf_ce   = {5'd0, tidx[3:0]} + {1'b0, b};                // TFILL ends before clipping
    wire [8:0]  tf_re   = {5'd0, tidx[7:4]} + {1'b0, c};

    task plot(input signed [12:0] px, input signed [12:0] py, input [3:0] pc);
        begin
            if (px >= 0 && px < W && py >= 0 && py < H) begin
                wr_en    <= 1'b1;
                wr_addr  <= {py[5:0], px[5:0]};          // y*64 + x
                wr_data  <= pc;
                wr_front <= ~dbl;
            end
        end
    endtask

    task start_rect(input signed [10:0] x, input signed [10:0] y, input [9:0] w, input [9:0] h,
                    input [3:0] color, input [5:0] back_to);
        begin
            rx0 <= x; rx1 <= x + $signed({1'b0, w}); ry1 <= y + $signed({1'b0, h});
            xx <= x; yy <= y; rc <= color;
            st  <= (w == 0 || h == 0) ? back_to : S_RECT;
            ret <= back_to;
        end
    endtask

    task start_char(input signed [10:0] x, input signed [10:0] y, input [7:0] code,
                    input [3:0] color, input [5:0] back_to);
        begin
            chx <= x; chy <= y; chcode <= code; chc <= color; r <= 3'd0; col <= 3'd0;
            ret <= back_to; st <= S_CHAR;
        end
    endtask

    always @(posedge clk) begin
        wr_en    <= 1'b0;
        tx_start <= 1'b0;
        if (rst) begin
            st <= S_IDLE; dbl <= 1'b1; fg <= 4'd14; cx <= 8'd0; cy <= 8'd0; err <= 1'b0;
        end else begin
            case (st)
            S_IDLE: if (cmd_valid) begin
                op <= cmd_op; a <= cmd_a; b <= cmd_b; c <= cmd_c; d <= cmd_d; e <= cmd_e;
                bad <= cmd_bad;
                st <= S_DISPATCH;
            end

            S_DISPATCH: begin
                cmds <= cmds + 16'd1;
                last_op <= op;
                ack_status <= 8'd0;
                if (bad) begin
                    ack_status <= 8'd2; err <= 1'b1; st <= S_ACK;
                end else case (op)
                    8'h00: st <= S_ACK;                                           // NOP
                    8'h01: begin i <= 12'd0; cx <= 8'd0; cy <= 8'd0; st <= S_CLEAR; end
                    8'h02: begin plot(sa, sb, c[3:0]); st <= S_ACK; end            // PIXEL
                    8'h03: begin                                                  // LINE
                        lx <= sa; ly <= sb; lx1 <= sc; ly1 <= sd; lc <= e[3:0];
                        ldx <= adx; ldy <= -ady;
                        lsx <= (sa < sc) ? 13'sd1 : -13'sd1;
                        lsy <= (sb < sd) ? 13'sd1 : -13'sd1;
                        lerr <= adx - ady;
                        st <= S_LINE;
                    end
                    8'h04: start_rect({3'd0, a}, {3'd0, b}, {2'd0, c}, {2'd0, d}, e[3:0], S_ACK);
                    8'h05: start_char({3'd0, a}, {3'd0, b}, c, d[3:0], S_ACK);
                    8'h06: begin pc_code <= a; putc_ret <= S_ACK; st <= S_PUTC; end
                    8'h07: begin pn_digits <= dec_rom[a]; pn_idx <= 2'd0; st <= S_PUTN_NEXT; end
                    8'h08: begin fg <= a[3:0]; st <= S_ACK; end                  // COLOR
                    8'h09: begin cx <= a; cy <= b; st <= S_ACK; end              // CURSOR
                    8'h0A: begin i <= 12'd0; st <= S_FLIP_RD; end                // FLIP
                    8'h0B: if (!tile_ok) begin ack_status <= 8'd3; err <= 1'b1; st <= S_ACK; end
                           else begin                                            // TILE
                               tile_mem[tidx] <= b;
                               start_rect(tile_ax, tile_ay, 10'd4, 10'd4, tile_rom[b], S_ACK);
                           end
                    8'h0C: if (!tile_ok) begin ack_status <= 8'd3; err <= 1'b1; st <= S_ACK; end
                           else begin                                            // TFILL
                               tc <= {1'b0, tidx[3:0]}; tr <= tidx[7:4]; tf_c0 <= tidx[3:0];
                               tf_cend <= (tf_ce > 9'd16) ? 5'd16 : tf_ce[4:0];
                               tf_rend <= (tf_re > 9'd13) ? 4'd13 : tf_re[3:0];
                               tf_val <= d; st <= S_TFILL;
                           end
                    8'h0D: begin i <= 12'd0; st <= S_TDUMP_A; end                // TDUMP
                    8'h0E: begin dbl <= a[0]; st <= S_ACK; end                   // SETMODE
                    8'h0F: begin i <= 12'd0; st <= S_DUMP_A; end                 // DUMP
                    default: begin ack_status <= 8'd1; err <= 1'b1; st <= S_ACK; end
                endcase
            end

            // ---- CLEAR: fill the drawing target -------------------------------------
            S_CLEAR: begin
                wr_en <= 1'b1; wr_addr <= i; wr_data <= a[3:0]; wr_front <= ~dbl;
                if (i == NPIX - 1) st <= S_ACK;
                i <= i + 12'd1;
            end

            // ---- RECT: one pixel per cycle, row by row -------------------------------
            S_RECT: begin
                plot(xx, yy, rc);
                if (xx + 1 == rx1) begin
                    xx <= rx0;
                    if (yy + 1 == ry1) st <= ret;
                    else yy <= yy + 1;
                end else xx <= xx + 1;
            end

            // ---- CHAR: 5x7 glyph, one pixel per cycle ---------------------------------
            S_CHAR: begin
                if (frow[3'd4 - col]) plot(chx + col, chy + r, chc);
                if (col == 3'd4) begin
                    col <= 3'd0;
                    if (r == 3'd6) st <= ret;
                    else r <= r + 3'd1;
                end else col <= col + 3'd1;
            end

            // ---- LINE: Bresenham, one pixel per cycle --------------------------------
            S_LINE: begin
                plot(lx, ly, lc);
                if (lx == lx1 && ly == ly1) st <= S_ACK;
                else begin
                    lerr <= lerr + ((e2 >= ldy) ? ldy : 13'sd0) + ((e2 <= ldx) ? ldx : 13'sd0);
                    if (e2 >= ldy) lx <= lx + lsx;
                    if (e2 <= ldx) ly <= ly + lsy;
                end
            end

            // ---- PUTC: terminal-style character (10 columns x 6 rows, wrap, scroll) ----
            S_PUTC: begin
                if (pc_code == 8'd10) begin
                    cx <= 8'd0; cy <= cy + 8'd8; st <= S_PUTC_POST;
                end else begin
                    if (cx > 8'd59) begin cx <= 8'd0; cy <= cy + 8'd8; end   // cx + 5 > 64: wrap
                    st <= S_PUTC_CHK;
                end
            end
            S_PUTC_CHK: begin
                if (cy > 8'd45) begin scroll_ret <= S_PUTC_ERASE; i <= 12'd0; st <= S_SCROLL_RD; end
                else st <= S_PUTC_ERASE;
            end
            S_PUTC_ERASE: start_rect({3'd0, cx}, {3'd0, cy}, 10'd6, 10'd8, 4'd0, S_PUTC_DRAW);
            S_PUTC_DRAW:  start_char({3'd0, cx}, {3'd0, cy}, pc_code, fg, S_PUTC_ADV);
            S_PUTC_ADV:   begin cx <= cx + 8'd6; st <= S_PUTC_POST; end
            S_PUTC_POST: begin
                if (cy > 8'd45) begin scroll_ret <= putc_ret; i <= 12'd0; st <= S_SCROLL_RD; end
                else st <= putc_ret;
            end

            // ---- scroll the drawing target up 8 rows --------------------------------
            S_SCROLL_RD:   begin rd_addr <= i + 12'd512; st <= S_SCROLL_WAIT; end
            S_SCROLL_WAIT: st <= S_SCROLL_WR;
            S_SCROLL_WR: begin
                wr_en <= 1'b1; wr_addr <= i; wr_front <= ~dbl;
                wr_data <= dbl ? rd_back_q : rd_front_q;
                if (i == NPIX - 513) st <= S_SCROLL_ZERO;
                else st <= S_SCROLL_RD;
                i <= i + 12'd1;
            end
            S_SCROLL_ZERO: begin
                wr_en <= 1'b1; wr_addr <= i; wr_data <= 4'd0; wr_front <= ~dbl;
                if (i == NPIX - 1) begin cy <= cy - 8'd8; st <= scroll_ret; end
                i <= i + 12'd1;
            end

            // ---- FLIP: copy back -> front (and the VGA mirror) -----------------------
            S_FLIP_RD:   begin rd_addr <= i; st <= S_FLIP_WAIT; end
            S_FLIP_WAIT: st <= S_FLIP_WR;
            S_FLIP_WR: begin
                wr_en <= 1'b1; wr_addr <= i; wr_data <= rd_back_q; wr_front <= 1'b1;
                if (i == NPIX - 1) begin frames <= frames + 16'd1; st <= S_ACK; end
                else st <= S_FLIP_RD;
                i <= i + 12'd1;
            end

            // ---- PUTN: the byte's decimal digits through PUTC -------------------------
            S_PUTN_NEXT: begin
                if (pn_idx == 2'd3 || pn_digit == 8'd0) st <= S_ACK;
                else begin pc_code <= pn_digit; putc_ret <= S_PUTN_STEP; st <= S_PUTC; end
            end
            S_PUTN_STEP: begin pn_idx <= pn_idx + 2'd1; st <= S_PUTN_NEXT; end

            // ---- DUMP: front buffer, two pixels per byte, high nibble first ------------
            S_DUMP_A: begin rd_addr <= i; st <= S_DUMP_B; end
            S_DUMP_B: begin rd_addr <= i + 12'd1; st <= S_DUMP_C; end
            S_DUMP_C: begin hold <= rd_front_q; st <= S_DUMP_D; end
            S_DUMP_D: begin tx_byte <= {hold, rd_front_q}; tx_ret <= S_DUMP_E; st <= S_TX_REQ; end
            S_DUMP_E: begin
                if (i == NPIX - 2) st <= S_IDLE;          // no ack after a dump
                else begin i <= i + 12'd2; st <= S_DUMP_A; end
            end

            // ---- TFILL: row by row, each tile stored then painted by the RECT engine ---
            S_TFILL: begin
                if (tr >= tf_rend) st <= S_ACK;
                else if (tc >= tf_cend) begin tc <= {1'b0, tf_c0}; tr <= tr + 4'd1; end
                else begin
                    tile_mem[{tr[3:0], tc[3:0]}] <= tf_val;
                    start_rect(tf_x, tf_y, 10'd4, 10'd4, tile_rom[tf_val], S_TFILL_STEP);
                end
            end
            S_TFILL_STEP: begin tc <= tc + 5'd1; st <= S_TFILL; end

            // ---- TDUMP: the 208 tile bytes in address order --------------------------
            S_TDUMP_A: begin tx_byte <= tile_mem[i[7:0]]; tx_ret <= S_TDUMP_B; st <= S_TX_REQ; end
            S_TDUMP_B: begin
                if (i == NTILES - 1) st <= S_IDLE;       // no ack after a tile dump
                else begin i <= i + 12'd1; st <= S_TDUMP_A; end
            end

            // ---- acknowledgement: 0x5A, opcode, status -------------------------------
            S_ACK:      begin ack_n <= 2'd0; st <= S_ACK_SEND; end
            S_ACK_SEND: begin
                tx_byte <= (ack_n == 2'd0) ? 8'h5A : (ack_n == 2'd1) ? op : ack_status;
                tx_ret <= S_ACK_NEXT; st <= S_TX_REQ;
            end
            S_ACK_NEXT: begin
                if (ack_n == 2'd2) st <= S_IDLE;
                else begin ack_n <= ack_n + 2'd1; st <= S_ACK_SEND; end
            end

            // ---- send tx_byte, then go to tx_ret ---------------------------------------
            S_TX_REQ: if (!tx_busy) begin tx_start <= 1'b1; tx_data <= tx_byte; st <= S_TX_W1; end
            S_TX_W1:  st <= S_TX_W2;                       // uart_tx raises busy this cycle
            S_TX_W2:  if (!tx_busy) st <= tx_ret;

            default: st <= S_IDLE;
            endcase
        end
    end
endmodule
