// VGA 640x480 @ 60 Hz from the 100 MHz clock (25 MHz pixel enable).
// The 64x52 framebuffer is scaled x10 across and x9 down to 640x468, centred vertically
// (lines 6..473), so a 4x4-pixel tile is 40x36: nearly square.
// Pixel counters avoid any division: sub-pixel counters step 0..9 (x) and 0..8 (y).

module vga_out (
    input  wire        clk,
    input  wire        rst,
    output wire [11:0] fb_addr,     // to gpu_core.vga_addr (read latency 1 clock)
    input  wire [3:0]  fb_q,
    output reg  [3:0]  red,
    output reg  [3:0]  green,
    output reg  [3:0]  blue,
    output reg         hsync,
    output reg         vsync
);
    reg [1:0] div = 2'd0;
    wire pe = (div == 2'd3);                     // one pixel every 4 clocks
    reg [9:0] h = 10'd0, v = 10'd0;
    reg [5:0] fbx = 6'd0;  reg [3:0] subx = 4'd0;
    reg [5:0] fby = 6'd0;  reg [3:0] suby = 4'd0;
    assign fb_addr = {fby, fbx};

    initial begin red = 0; green = 0; blue = 0; hsync = 1'b1; vsync = 1'b1; end

    // CGA palette, 4 bits per channel
    function [11:0] palette(input [3:0] idx);
        case (idx)
            4'd0: palette = 12'h000;  4'd1: palette = 12'h00A;  4'd2: palette = 12'h0A0;  4'd3: palette = 12'h0AA;
            4'd4: palette = 12'hA00;  4'd5: palette = 12'hA0A;  4'd6: palette = 12'hA50;  4'd7: palette = 12'hAAA;
            4'd8: palette = 12'h555;  4'd9: palette = 12'h55F;  4'd10: palette = 12'h5F5; 4'd11: palette = 12'h5FF;
            4'd12: palette = 12'hF55; 4'd13: palette = 12'hF5F; 4'd14: palette = 12'hFF5; default: palette = 12'hFFF;
        endcase
    endfunction

    wire in_fb  = (h < 10'd640) && (v >= 10'd6) && (v < 10'd474);
    wire border = (h < 10'd640) && (v < 10'd480) && !in_fb &&
                  ((v == 10'd4) || (v == 10'd475));              // thin frame lines above/below
    wire [11:0] rgb = in_fb ? palette(fb_q) : (border ? 12'h333 : 12'h000);

    always @(posedge clk) begin
        if (rst) begin
            div <= 2'd0; h <= 10'd0; v <= 10'd0; fbx <= 6'd0; subx <= 4'd0; fby <= 6'd0; suby <= 4'd0;
        end else begin
            div <= div + 2'd1;
            if (pe) begin
                // outputs for the pixel we are leaving (fb_q is valid: its address is 3+ clocks old)
                {red, green, blue} <= rgb;
                hsync <= ~((h >= 10'd656) && (h < 10'd752));
                vsync <= ~((v >= 10'd490) && (v < 10'd492));
                // advance to the next pixel
                if (h == 10'd799) begin
                    h <= 10'd0; fbx <= 6'd0; subx <= 4'd0;
                    if (v == 10'd524) v <= 10'd0; else v <= v + 10'd1;
                    if (v == 10'd5) begin fby <= 6'd0; suby <= 4'd0; end
                    else if (v >= 10'd6 && v < 10'd473) begin
                        if (suby == 4'd8) begin suby <= 4'd0; fby <= fby + 6'd1; end
                        else suby <= suby + 4'd1;
                    end
                end else begin
                    h <= h + 10'd1;
                    if (h < 10'd639) begin
                        if (subx == 4'd9) begin subx <= 4'd0; fbx <= fbx + 6'd1; end
                        else subx <= subx + 4'd1;
                    end
                end
            end
        end
    end
endmodule


// Four-digit hexadecimal 7-segment display, multiplexed at ~1.5 kHz (Basys 3: active low).
module seg7_hex (
    input  wire        clk,
    input  wire [15:0] value,
    output reg  [6:0]  seg,      // {g,f,e,d,c,b,a}: seg[0] = a
    output reg  [3:0]  an
);
    reg [17:0] refresh = 18'd0;
    always @(posedge clk) refresh <= refresh + 18'd1;
    wire [1:0] digit = refresh[17:16];
    reg  [3:0] nib;
    always @(*) begin
        case (digit)
            2'd0: begin an = 4'b1110; nib = value[3:0];   end
            2'd1: begin an = 4'b1101; nib = value[7:4];   end
            2'd2: begin an = 4'b1011; nib = value[11:8];  end
            default: begin an = 4'b0111; nib = value[15:12]; end
        endcase
        case (nib)                       // gfedcba, 0 = segment on
            4'h0: seg = 7'b1000000; 4'h1: seg = 7'b1111001; 4'h2: seg = 7'b0100100; 4'h3: seg = 7'b0110000;
            4'h4: seg = 7'b0011001; 4'h5: seg = 7'b0010010; 4'h6: seg = 7'b0000010; 4'h7: seg = 7'b1111000;
            4'h8: seg = 7'b0000000; 4'h9: seg = 7'b0010000; 4'hA: seg = 7'b0001000; 4'hB: seg = 7'b0000011;
            4'hC: seg = 7'b1000110; 4'hD: seg = 7'b0100001; 4'hE: seg = 7'b0000110; default: seg = 7'b0001110;
        endcase
    end
endmodule
