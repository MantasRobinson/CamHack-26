// UART receiver and transmitter, 8N1. CLKS_PER_BIT = clock / baud (100 MHz / 115200 = 868).

module uart_rx #(parameter CLKS_PER_BIT = 868) (
    input  wire       clk,
    input  wire       rst,
    input  wire       rx,
    output reg        valid,     // one-cycle pulse when data holds a new byte
    output reg  [7:0] data
);
    reg rx_s1 = 1'b1, rx_s2 = 1'b1;      // two-flop synchroniser: rx comes from another clock domain
    always @(posedge clk) begin
        rx_s1 <= rx;
        rx_s2 <= rx_s1;
    end

    localparam IDLE = 2'd0, START = 2'd1, BITS = 2'd2, STOP = 2'd3;
    reg [1:0]  st   = IDLE;
    reg [15:0] cnt  = 16'd0;
    reg [2:0]  bitn = 3'd0;
    reg [7:0]  sh   = 8'd0;

    initial begin valid = 1'b0; data = 8'd0; end

    always @(posedge clk) begin
        valid <= 1'b0;
        if (rst) begin
            st  <= IDLE;
            cnt <= 16'd0;
        end else begin
            case (st)
                IDLE: if (!rx_s2) begin st <= START; cnt <= 16'd0; end
                START: begin                          // check the start bit in its middle
                    if (cnt == CLKS_PER_BIT / 2 - 1) begin
                        cnt <= 16'd0;
                        if (!rx_s2) begin st <= BITS; bitn <= 3'd0; end
                        else st <= IDLE;
                    end else cnt <= cnt + 16'd1;
                end
                BITS: begin                           // sample each data bit in its middle, LSB first
                    if (cnt == CLKS_PER_BIT - 1) begin
                        cnt <= 16'd0;
                        sh  <= {rx_s2, sh[7:1]};
                        if (bitn == 3'd7) st <= STOP;
                        else bitn <= bitn + 3'd1;
                    end else cnt <= cnt + 16'd1;
                end
                STOP: begin
                    if (cnt == CLKS_PER_BIT - 1) begin
                        cnt <= 16'd0;
                        st  <= IDLE;
                        if (rx_s2) begin valid <= 1'b1; data <= sh; end   // framing error: drop
                    end else cnt <= cnt + 16'd1;
                end
            endcase
        end
    end
endmodule


module uart_tx #(parameter CLKS_PER_BIT = 868) (
    input  wire       clk,
    input  wire       rst,
    input  wire       start,     // pulse with data while busy is low
    input  wire [7:0] data,
    output reg        tx,
    output wire       busy
);
    reg [9:0]  sh  = 10'h3FF;
    reg [3:0]  n   = 4'd0;
    reg [15:0] cnt = 16'd0;
    reg        act = 1'b0;
    assign busy = act;

    initial tx = 1'b1;

    always @(posedge clk) begin
        if (rst) begin
            act <= 1'b0;
            tx  <= 1'b1;
        end else if (!act) begin
            tx <= 1'b1;
            if (start) begin
                act <= 1'b1;
                sh  <= {1'b1, data, 1'b0};           // stop bit, data (LSB first), start bit
                n   <= 4'd0;
                cnt <= 16'd0;
                tx  <= 1'b0;
            end
        end else if (cnt == CLKS_PER_BIT - 1) begin
            cnt <= 16'd0;
            if (n == 4'd9) begin
                act <= 1'b0;
                tx  <= 1'b1;
            end else begin
                n  <= n + 4'd1;
                tx <= sh[n + 4'd1];
            end
        end else cnt <= cnt + 16'd1;
    end
endmodule
