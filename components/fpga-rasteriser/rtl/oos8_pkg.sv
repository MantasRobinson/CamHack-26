`timescale 1ns / 1ps

package oos8_pkg;
    localparam int unsigned FB_W       = 64;
    localparam int unsigned FB_H       = 52;
    localparam int unsigned NPIX       = FB_W * FB_H; // 3328 pixels
    localparam int unsigned NTILES     = 208;         // 16 x 13 tiles (CPU 0x30..0xFF)
    localparam int unsigned DUMP_BYTES = NPIX / 2;    // 1664 bytes (2 x 4-bit px/byte)

    localparam logic [7:0] FRAME_SYNC = 8'hA5;
    localparam logic [7:0] ACK_SYNC   = 8'h5A;

    typedef enum logic [7:0] {
        OP_NOP     = 8'h00,
        OP_CLEAR   = 8'h01,
        OP_PIXEL   = 8'h02,
        OP_LINE    = 8'h03,
        OP_RECT    = 8'h04,
        OP_CHAR    = 8'h05,
        OP_PUTC    = 8'h06,
        OP_PUTN    = 8'h07,
        OP_COLOR   = 8'h08,
        OP_CURSOR  = 8'h09,
        OP_FLIP    = 8'h0A,
        OP_TILE    = 8'h0B,
        OP_TFILL   = 8'h0C,
        OP_TDUMP   = 8'h0D,
        OP_SETMODE = 8'h0E,
        OP_DUMP    = 8'h0F
    } opcode_e;

    typedef enum logic [7:0] {
        ST_OK       = 8'h00,
        ST_BAD_OP   = 8'h01,
        ST_BAD_CSUM = 8'h02,
        ST_BAD_TILE = 8'h03
    } status_e;

    typedef struct packed {
        logic       bad;
        logic [7:0] op;
        logic [7:0] a;
        logic [7:0] b;
        logic [7:0] c;
        logic [7:0] d;
        logic [7:0] e;
    } cmd_t;
endpackage