`timescale 1ns / 1ps

module fb_mem
    import oos8_pkg::*;
#(
    parameter string FONT_FILE = "mem/font.mem",
    parameter string DEC_FILE  = "mem/decimal.mem",
    parameter string TILE_FILE = "mem/tiles.mem"
) (
    input  logic        clk,
    // Framebuffer write port (1 pixel/cycle)
    input  logic        fb_wr_en,
    input  logic        fb_wr_front,
    input  logic [11:0] fb_wr_addr,
    input  logic [3:0]  fb_wr_data,
    // Framebuffer read port (1-cycle latency)
    input  logic [11:0] fb_rd_addr,
    output logic [3:0]  fb_rd_back_q,
    output logic [3:0]  fb_rd_front_q,
    // Memory-mapped tile RAM (CPU 0x30..0xFF -> 0..207)
    input  logic        tile_wr_en,
    input  logic [7:0]  tile_wr_addr,
    input  logic [7:0]  tile_wr_data,
    input  logic [7:0]  tile_rd_addr,
    output logic [7:0]  tile_rd_q,
    // Synchronous lookup ROMs (1-cycle latency)
    input  logic [10:0] font_addr,
    output logic [4:0]  font_q,
    input  logic [7:0]  dec_addr,
    output logic [23:0] dec_q,
    input  logic [7:0]  tile_rom_addr,
    output logic [3:0]  tile_rom_q
);
    (* ram_style = "block" *)       logic [3:0]  back_mem  [0:NPIX-1];
    (* ram_style = "block" *)       logic [3:0]  front_mem [0:NPIX-1];
    (* ram_style = "distributed" *) logic [7:0]  tile_mem  [0:NTILES-1];

    (* rom_style = "block" *)       logic [4:0]  font_rom  [0:256*7-1];
    (* rom_style = "block" *)       logic [23:0] dec_rom   [0:255];
    (* rom_style = "distributed" *) logic [3:0]  tile_rom  [0:255];

    initial begin
        for (int k = 0; k < NPIX; k++) begin
            back_mem[k]  = 4'd0;
            front_mem[k] = 4'd0;
        end
        for (int k = 0; k < NTILES; k++) begin
            tile_mem[k] = 8'd0;
        end
        $readmemb(FONT_FILE, font_rom);
        $readmemh(DEC_FILE,  dec_rom);
        $readmemh(TILE_FILE, tile_rom);
    end

    always_ff @(posedge clk) begin
        if (fb_wr_en &&  fb_wr_front) front_mem[fb_wr_addr] <= fb_wr_data;
        if (fb_wr_en && !fb_wr_front) back_mem[fb_wr_addr]  <= fb_wr_data;
        fb_rd_back_q  <= back_mem[fb_rd_addr];
        fb_rd_front_q <= front_mem[fb_rd_addr];
    end

    always_ff @(posedge clk) begin
        if (tile_wr_en) tile_mem[tile_wr_addr] <= tile_wr_data;
        tile_rd_q <= tile_mem[tile_rd_addr];
    end

    always_ff @(posedge clk) begin
        font_q     <= font_rom[font_addr];
        dec_q      <= dec_rom[dec_addr];
        tile_rom_q <= tile_rom[tile_rom_addr];
    end
endmodule