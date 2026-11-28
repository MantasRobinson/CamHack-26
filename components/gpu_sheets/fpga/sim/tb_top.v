// Synthesisable testbench (simulated with Yosys CXXRTL): plays the PC's role over the real UART pins.
// A ROM of command frames (tb_cmds.mem: first two bytes = frame count) is sent one frame at a
// time through a uart_tx into the board's RsRx; after each frame it waits for the 3-byte ack
// (TDUMP: its 128 tile bytes; DUMP has no reply to wait for, so it must be last). Every byte the board sends back is captured as
// cap_valid / cap_data and exposed on ports for the C++ drivers (sim_main.cpp, vga_main.cpp).

module tb_top #(parameter CLKS_PER_BIT = 8, parameter WITH_VIDEO = 0) (
    input  wire        clk,
    output wire        cap_valid_o,     // a byte from the board arrived (one cycle)
    output wire [7:0]  cap_data_o,
    output wire [15:0] received_o,
    output wire [11:0] rgb_o,           // VGA, for the video test
    output wire        hsync_o,
    output wire        vsync_o
);
    wire board_rx, board_tx;

    top_basys3 #(.CLKS_PER_BIT(CLKS_PER_BIT), .WITH_VIDEO(WITH_VIDEO)) dut (
        .clk(clk), .btnC(1'b0), .RsRx(board_rx), .RsTx(board_tx),
        .vgaRed(rgb_o[11:8]), .vgaGreen(rgb_o[7:4]), .vgaBlue(rgb_o[3:0]),
        .Hsync(hsync_o), .Vsync(vsync_o), .seg(), .dp(), .an(), .led());

    // ---- host side: send frames ----------------------------------------------------
    reg [7:0] rom [0:8191];
    initial $readmemh("tb_cmds.mem", rom);

    reg        drv_start = 1'b0;
    reg [7:0]  drv_data = 8'd0;
    wire       drv_busy;
    uart_tx #(.CLKS_PER_BIT(CLKS_PER_BIT)) host_tx (.clk(clk), .rst(1'b0), .start(drv_start),
                                                    .data(drv_data), .tx(board_rx), .busy(drv_busy));

    wire       cap_valid;
    wire [7:0] cap_data;
    uart_rx #(.CLKS_PER_BIT(CLKS_PER_BIT)) host_rx (.clk(clk), .rst(1'b0), .rx(board_tx),
                                                    .valid(cap_valid), .data(cap_data));

    reg [15:0] received = 16'd0;
    always @(posedge clk) if (cap_valid) received <= received + 16'd1;
    assign cap_valid_o = cap_valid;
    assign cap_data_o  = cap_data;
    assign received_o  = received;

    localparam D_START = 3'd0, D_SEND = 3'd1, D_W1 = 3'd2, D_W2 = 3'd3, D_ACK = 3'd4, D_DONE = 3'd5;
    reg [2:0]  ds = D_START;
    reg [15:0] frames_total = 16'd0, frame = 16'd0, acks_expected = 16'd0;
    reg [12:0] idx = 13'd2;
    reg [2:0]  byte_in_frame = 3'd0;
    reg [7:0]  frame_op = 8'd0;
    reg [7:0]  boot = 8'd0;                     // let reset synchronisers settle

    always @(posedge clk) begin
        drv_start <= 1'b0;
        case (ds)
            D_START: begin
                boot <= boot + 8'd1;
                if (boot == 8'd20) begin frames_total <= {rom[0], rom[1]}; ds <= D_SEND; end
            end
            D_SEND: if (frame == frames_total) ds <= D_DONE;
                    else if (!drv_busy) begin
                        drv_data <= rom[idx]; drv_start <= 1'b1;
                        if (byte_in_frame == 3'd1) frame_op <= rom[idx];
                        ds <= D_W1;
                    end
            D_W1: ds <= D_W2;
            D_W2: if (!drv_busy) begin
                idx <= idx + 13'd1;
                if (byte_in_frame == 3'd7) begin
                    byte_in_frame <= 3'd0;
                    frame <= frame + 16'd1;
                    if (frame_op == 8'h0F) ds <= D_SEND;            // DUMP: no ack to wait for
                    else if (frame_op == 8'h0D) begin               // TDUMP: wait for its 128 bytes
                        acks_expected <= acks_expected + 16'd128; ds <= D_ACK;
                    end else begin acks_expected <= acks_expected + 16'd3; ds <= D_ACK; end
                end else begin
                    byte_in_frame <= byte_in_frame + 3'd1;
                    ds <= D_SEND;
                end
            end
            D_ACK: if (received >= acks_expected) ds <= D_SEND;
            default: ;
        endcase
    end
endmodule
