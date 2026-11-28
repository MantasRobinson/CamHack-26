// Basys 3 top level for the OoS-8 GPU.
//   USB-UART (115200 8N1) <-> command frames: 0xA5 op a b c d e checksum  ->  ack 0x5A op status
//   VGA: the presented framebuffer, 64x52 scaled to 640x468
//   7-segment: frames presented (hex) | LEDs: [7:0] last opcode, 13 error, 14 busy, 15 double buffered
//   btnC: reset

module cmd_parser (
    input  wire       clk,
    input  wire       rst,
    input  wire       rx_valid,
    input  wire [7:0] rx_data,
    input  wire       core_ready,
    output reg        cmd_valid,
    output reg        cmd_bad,
    output reg  [7:0] op, a, b, c, d, e
);
    reg       collecting = 1'b0;
    reg [2:0] n = 3'd0;
    reg [7:0] sum = 8'd0;
    initial begin cmd_valid = 0; cmd_bad = 0; op = 0; a = 0; b = 0; c = 0; d = 0; e = 0; end

    always @(posedge clk) begin
        cmd_valid <= 1'b0;
        if (rst) begin
            collecting <= 1'b0;
        end else if (rx_valid) begin
            if (!collecting) begin
                if (rx_data == 8'hA5) begin collecting <= 1'b1; n <= 3'd0; sum <= 8'd0; end
            end else begin
                case (n)
                    3'd0: op <= rx_data;  3'd1: a <= rx_data;  3'd2: b <= rx_data;
                    3'd3: c <= rx_data;   3'd4: d <= rx_data;  3'd5: e <= rx_data;
                    default: ;
                endcase
                if (n == 3'd6) begin                    // checksum byte
                    collecting <= 1'b0;
                    if (core_ready) begin               // host waits for each ack, so this holds
                        cmd_valid <= 1'b1;
                        cmd_bad   <= (sum != rx_data);
                    end
                end else begin
                    sum <= sum + rx_data;
                    n   <= n + 3'd1;
                end
            end
        end
    end
endmodule


module top_basys3 #(
    parameter CLKS_PER_BIT = 868,       // 100 MHz / 115200 baud
    parameter WITH_VIDEO   = 1          // 0 in simulation to keep traces small
) (
    input  wire        clk,
    input  wire        btnC,
    input  wire        RsRx,
    output wire        RsTx,
    output wire [3:0]  vgaRed,
    output wire [3:0]  vgaGreen,
    output wire [3:0]  vgaBlue,
    output wire        Hsync,
    output wire        Vsync,
    output wire [6:0]  seg,
    output wire        dp,
    output wire [3:0]  an,
    output wire [15:0] led
);
    reg [1:0] rst_sync = 2'b11;
    always @(posedge clk) rst_sync <= {rst_sync[0], btnC};
    wire rst = rst_sync[1];

    wire       rx_valid;
    wire [7:0] rx_data;
    uart_rx #(.CLKS_PER_BIT(CLKS_PER_BIT)) u_rx (.clk(clk), .rst(rst), .rx(RsRx), .valid(rx_valid), .data(rx_data));

    wire       core_ready, cmd_valid, cmd_bad;
    wire [7:0] op, a, b, c, d, e;
    cmd_parser u_parse (.clk(clk), .rst(rst), .rx_valid(rx_valid), .rx_data(rx_data),
                        .core_ready(core_ready), .cmd_valid(cmd_valid), .cmd_bad(cmd_bad),
                        .op(op), .a(a), .b(b), .c(c), .d(d), .e(e));

    wire        tx_start, tx_busy;
    wire [7:0]  tx_data;
    wire [11:0] vga_addr;
    wire [3:0]  vga_q;
    wire [15:0] frames, cmds;
    wire [7:0]  last_op;
    wire        dbl, err;
    gpu_core u_core (.clk(clk), .rst(rst), .cmd_valid(cmd_valid), .cmd_bad(cmd_bad),
                     .cmd_op(op), .cmd_a(a), .cmd_b(b), .cmd_c(c), .cmd_d(d), .cmd_e(e),
                     .ready(core_ready), .tx_start(tx_start), .tx_data(tx_data), .tx_busy(tx_busy),
                     .vga_addr(vga_addr), .vga_q(vga_q), .frames(frames), .cmds(cmds),
                     .last_op(last_op), .dbl(dbl), .err(err));

    uart_tx #(.CLKS_PER_BIT(CLKS_PER_BIT)) u_tx (.clk(clk), .rst(rst), .start(tx_start), .data(tx_data),
                                                 .tx(RsTx), .busy(tx_busy));

    generate if (WITH_VIDEO) begin : g_video
        vga_out  u_vga (.clk(clk), .rst(rst), .fb_addr(vga_addr), .fb_q(vga_q),
                        .red(vgaRed), .green(vgaGreen), .blue(vgaBlue), .hsync(Hsync), .vsync(Vsync));
        seg7_hex u_seg (.clk(clk), .value(frames), .seg(seg), .an(an));
    end else begin : g_novideo
        assign vga_addr = 12'd0;
        assign {vgaRed, vgaGreen, vgaBlue} = 12'h000;
        assign Hsync = 1'b1; assign Vsync = 1'b1;
        assign seg = 7'h7F;  assign an = 4'hF;
    end endgenerate

    assign dp  = 1'b1;
    assign led = {dbl, ~core_ready, err, cmds[4:0], last_op};
endmodule
