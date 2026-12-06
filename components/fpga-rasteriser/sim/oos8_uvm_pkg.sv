`timescale 1ns / 1ps

package oos8_uvm_pkg;
    import uvm_pkg::*;
    import oos8_pkg::*;
    `include "uvm_macros.svh"

    typedef virtual oos8_uart_if #(16, 2) uart_vif_t;

    // =========================================================================
    // Sequence Item
    // =========================================================================
    class oos8_seq_item extends uvm_sequence_item;
        rand byte unsigned op;
        rand byte unsigned a, b, c, d, e;
        rand bit           bad_csum;
        rand int unsigned  leading_noise;
        bit                burst_mode; // 1 = do not wait for idle gap after frame

        `uvm_object_utils_begin(oos8_seq_item)
            `uvm_field_int(op,            UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(a,             UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(b,             UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(c,             UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(d,             UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(e,             UVM_ALL_ON | UVM_HEX)
            `uvm_field_int(bad_csum,      UVM_ALL_ON)
            `uvm_field_int(leading_noise, UVM_ALL_ON)
            `uvm_field_int(burst_mode,    UVM_ALL_ON)
        `uvm_object_utils_end

        constraint c_default {
            op dist {
                [8'h00:8'h0C] := 80,
                8'h0E         := 8,
                8'h0D         := 4,
                8'h0F         := 2,
                [8'h10:8'hFF] := 6
            };
            bad_csum dist { 0 := 92, 1 := 8 };
            leading_noise dist { 0 := 85, [1:3] := 15 };
            if (op == OP_RECT) {
                a inside {[0:70]};
                b inside {[0:60]};
                c inside {[0:20]};
                d inside {[0:20]};
            }
            if (op == OP_LINE) {
                a inside {[0:68]};
                b inside {[0:56]};
                c inside {[0:68]};
                d inside {[0:56]};
            }
            if (op == OP_TILE || op == OP_TFILL) {
                a dist { [8'h30:8'hFF] := 88, [8'h00:8'h2F] := 12 };
                b inside {[0:6]};
                c inside {[0:6]};
            }
            if (op == OP_CURSOR) {
                a inside {[0:63]};
                b inside {[0:51]};
            }
        }

        function new(string name = "oos8_seq_item");
            super.new(name);
            burst_mode = 1'b0;
        endfunction
    endclass

    // =========================================================================
    // Driver
    // =========================================================================
    class oos8_driver extends uvm_driver #(oos8_seq_item);
        `uvm_component_utils(oos8_driver)

        uart_vif_t vif;
        uvm_analysis_port #(oos8_seq_item) req_ap;

        function new(string name, uvm_component parent);
            super.new(name, parent);
            req_ap = new("req_ap", this);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            if (!uvm_config_db#(uart_vif_t)::get(this, "", "vif", vif))
                `uvm_fatal("NOVIF", "Failed to get virtual interface 'vif'")
        endfunction

        task run_phase(uvm_phase phase);
            oos8_seq_item tr, tr_clone;
            byte unsigned csum, noise_b;

            vif.rs_rx = 1'b1;
            wait (!vif.rst);
            repeat (16) @(posedge vif.clk);

            forever begin
                seq_item_port.get_next_item(tr);
                $cast(tr_clone, tr.clone());
                req_ap.write(tr_clone);

                // Optional leading garbage bytes (never 0xA5)
                for (int n = 0; n < tr.leading_noise; n++) begin
                    noise_b = byte'(8'h21 + n);
                    if (noise_b == FRAME_SYNC) noise_b = 8'h22;
                    vif.send_byte(noise_b);
                end

                csum = byte'(tr.op + tr.a + tr.b + tr.c + tr.d + tr.e);
                if (tr.bad_csum) csum ^= 8'h01;

                vif.send_byte(FRAME_SYNC);
                vif.send_byte(tr.op);
                vif.send_byte(tr.a);
                vif.send_byte(tr.b);
                vif.send_byte(tr.c);
                vif.send_byte(tr.d);
                vif.send_byte(tr.e);
                vif.send_byte(csum);

                if (!tr.burst_mode) begin
                    if (tr.op == OP_DUMP && !tr.bad_csum)         repeat (140000) @(posedge vif.clk);
                    else if (tr.op == OP_TDUMP && !tr.bad_csum)   repeat (18000)  @(posedge vif.clk);
                    else if (tr.op == OP_CLEAR || tr.op == OP_FLIP) repeat (4000) @(posedge vif.clk);
                    else                                          repeat (1000)   @(posedge vif.clk);
                end

                seq_item_port.item_done();
            end
        endtask
    endclass

    // =========================================================================
    // Passive TX-Pin Monitor (captures every byte emitted on DUT RsTx)
    // =========================================================================
    class oos8_monitor extends uvm_monitor;
        `uvm_component_utils(oos8_monitor)

        uart_vif_t vif;
        uvm_analysis_port #(byte unsigned) rsp_byte_ap;

        function new(string name, uvm_component parent);
            super.new(name, parent);
            rsp_byte_ap = new("rsp_byte_ap", this);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            if (!uvm_config_db#(uart_vif_t)::get(this, "", "vif", vif))
                `uvm_fatal("NOVIF", "Failed to get virtual interface 'vif'")
        endfunction

        task run_phase(uvm_phase phase);
            byte unsigned rx_b;
            wait (!vif.rst);
            forever begin
                vif.recv_byte(rx_b);
                rsp_byte_ap.write(rx_b);
            end
        endtask
    endclass

    // =========================================================================
    // Agent
    // =========================================================================
    class oos8_agent extends uvm_agent;
        `uvm_component_utils(oos8_agent)

        uvm_sequencer #(oos8_seq_item) sqr;
        oos8_driver                    drv;
        oos8_monitor                   mon;

        function new(string name, uvm_component parent);
            super.new(name, parent);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            sqr = uvm_sequencer#(oos8_seq_item)::type_id::create("sqr", this);
            drv = oos8_driver::type_id::create("drv", this);
            mon = oos8_monitor::type_id::create("mon", this);
        endfunction

        function void connect_phase(uvm_phase phase);
            super.connect_phase(phase);
            drv.seq_item_port.connect(sqr.seq_item_export);
        endfunction
    endclass

    // =========================================================================
    // Functional Coverage Collector
    // =========================================================================
    class oos8_coverage extends uvm_subscriber #(oos8_seq_item);
        `uvm_component_utils(oos8_coverage)

        oos8_seq_item cov_tr;

        covergroup cg_cmd;
            cp_op: coverpoint cov_tr.op {
                bins nop     = {OP_NOP};
                bins clear   = {OP_CLEAR};
                bins pixel   = {OP_PIXEL};
                bins line    = {OP_LINE};
                bins rect    = {OP_RECT};
                bins char_op = {OP_CHAR};
                bins putc    = {OP_PUTC};
                bins putn    = {OP_PUTN};
                bins color   = {OP_COLOR};
                bins cursor  = {OP_CURSOR};
                bins flip    = {OP_FLIP};
                bins tile    = {OP_TILE};
                bins tfill   = {OP_TFILL};
                bins tdump   = {OP_TDUMP};
                bins setmode = {OP_SETMODE};
                bins dump    = {OP_DUMP};
                bins invalid = {[8'h10:8'hFF]};
            }
            cp_bad_csum: coverpoint cov_tr.bad_csum {
                bins good = {0};
                bins bad  = {1};
            }
            cp_tile_bounds: coverpoint (cov_tr.a >= 8'h30) iff (cov_tr.op == OP_TILE || cov_tr.op == OP_TFILL) {
                bins valid_addr   = {1};
                bins invalid_addr = {0};
            }
            cp_dbl_mode: coverpoint cov_tr.a[0] iff (cov_tr.op == OP_SETMODE) {
                bins single_buf = {0};
                bins double_buf = {1};
            }
            cp_burst: coverpoint cov_tr.burst_mode {
                bins normal = {0};
                bins burst  = {1};
            }
        endgroup

        function new(string name, uvm_component parent);
            super.new(name, parent);
            cg_cmd = new();
        endfunction

        function void write(oos8_seq_item t);
            cov_tr = t;
            cg_cmd.sample();
        endfunction

        function void report_phase(uvm_phase phase);
            `uvm_info("COV", $sformatf("Functional Coverage = %.2f%%", cg_cmd.get_inst_coverage()), UVM_NONE)
        endfunction
    endclass

    // =========================================================================
    // Golden Reference Scoreboard (Pixel-Exact 64x52 Predictor)
    // =========================================================================
    `uvm_analysis_imp_decl(_req)
    `uvm_analysis_imp_decl(_rsp)

    class oos8_scoreboard extends uvm_scoreboard;
        `uvm_component_utils(oos8_scoreboard)

        uvm_analysis_imp_req #(oos8_seq_item, oos8_scoreboard) req_imp;
        uvm_analysis_imp_rsp #(byte unsigned, oos8_scoreboard) rsp_imp;

        // Golden architectural state
        logic [3:0]  back_fb  [0:NPIX-1];
        logic [3:0]  front_fb [0:NPIX-1];
        byte unsigned tile_mem [0:NTILES-1];
        logic [4:0]  font_rom [0:256*7-1];
        logic [23:0] dec_rom  [0:255];
        logic [3:0]  tile_rom [0:255];

        logic [3:0]   fg;
        byte unsigned cx, cy;
        bit           dbl;

        byte unsigned exp_q[$];
        int unsigned  bytes_checked;
        int unsigned  cmds_checked;
        int unsigned  mismatches;

        function new(string name, uvm_component parent);
            super.new(name, parent);
            req_imp = new("req_imp", this);
            rsp_imp = new("rsp_imp", this);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            $readmemb("mem/font.mem",   font_rom);
            $readmemh("mem/decimal.mem", dec_rom);
            $readmemh("mem/tiles.mem",  tile_rom);
            reset_model();
        endfunction

        function void reset_model();
            for (int k = 0; k < NPIX; k++) begin
                back_fb[k]  = 4'd0;
                front_fb[k] = 4'd0;
            end
            for (int k = 0; k < NTILES; k++) tile_mem[k] = 8'd0;
            fg            = 4'd14;
            cx            = 8'd0;
            cy            = 8'd0;
            dbl           = 1'b1;
            bytes_checked = 0;
            cmds_checked  = 0;
            mismatches    = 0;
        endfunction

        function bit is_drained();
            return (exp_q.size() == 0);
        endfunction

        function void push_ack(byte unsigned op, byte unsigned st);
            exp_q.push_back(ACK_SYNC);
            exp_q.push_back(op);
            exp_q.push_back(st);
        endfunction

        function void m_plot(int px, int py, logic [3:0] col);
            if (px >= 0 && px < int'(FB_W) && py >= 0 && py < int'(FB_H)) begin
                if (dbl) back_fb[py * FB_W + px]  = col;
                else     front_fb[py * FB_W + px] = col;
            end
        endfunction

        function void m_rect(int x, int y, int w, int h, logic [3:0] col);
            for (int yy = y; yy < y + h; yy++)
                for (int xx = x; xx < x + w; xx++)
                    m_plot(xx, yy, col);
        endfunction

        function void m_char(int x, int y, byte unsigned code, logic [3:0] col);
            logic [4:0] frow;
            for (int rr = 0; rr < 7; rr++) begin
                frow = font_rom[int'(code) * 7 + rr];
                for (int cc = 0; cc < 5; cc++) begin
                    if (frow[4 - cc]) m_plot(x + cc, y + rr, col);
                end
            end
        endfunction

        function void m_scroll();
            for (int k = 0; k < NPIX - 512; k++) begin
                if (dbl) back_fb[k]  = back_fb[k + 512];
                else     front_fb[k] = front_fb[k + 512];
            end
            for (int k = NPIX - 512; k < NPIX; k++) begin
                if (dbl) back_fb[k]  = 4'd0;
                else     front_fb[k] = 4'd0;
            end
            cy = byte'(cy - 8'd8);
        endfunction

        function void m_putc(byte unsigned code);
            if (code == 8'd10) begin
                cx = 8'd0;
                cy = byte'(cy + 8'd8);
                if (cy > 8'd45) m_scroll();
            end else begin
                if (cx > 8'd59) begin
                    cx = 8'd0;
                    cy = byte'(cy + 8'd8);
                end
                if (cy > 8'd45) m_scroll();
                m_rect(int'(cx), int'(cy), 6, 8, 4'd0);
                m_char(int'(cx), int'(cy), code, fg);
                cx = byte'(cx + 8'd6);
                if (cy > 8'd45) m_scroll();
            end
        endfunction

        function void m_line(int x0, int y0, int x1, int y1, logic [3:0] col);
            int lx, ly, dx, dy, sx, sy, err_v, e2;
            lx = x0; ly = y0;
            dx = (x1 > x0) ? (x1 - x0) : (x0 - x1);
            dy = -((y1 > y0) ? (y1 - y0) : (y0 - y1));
            sx = (x0 < x1) ? 1 : -1;
            sy = (y0 < y1) ? 1 : -1;
            err_v = dx + dy;
            forever begin
                m_plot(lx, ly, col);
                if (lx == x1 && ly == y1) break;
                e2 = 2 * err_v;
                if (e2 >= dy) begin err_v += dy; lx += sx; end
                if (e2 <= dx) begin err_v += dx; ly += sy; end
            end
        endfunction

        // Predict exact response bytes for each driven command
        function void write_req(oos8_seq_item tr);
            cmds_checked++;
            if (tr.bad_csum) begin
                push_ack(tr.op, ST_BAD_CSUM);
                return;
            end

            case (tr.op)
                OP_NOP: push_ack(tr.op, ST_OK);

                OP_CLEAR: begin
                    for (int k = 0; k < NPIX; k++) begin
                        if (dbl) back_fb[k]  = tr.a[3:0];
                        else     front_fb[k] = tr.a[3:0];
                    end
                    cx = 8'd0;
                    cy = 8'd0;
                    push_ack(tr.op, ST_OK);
                end

                OP_PIXEL: begin
                    m_plot(int'(tr.a), int'(tr.b), tr.c[3:0]);
                    push_ack(tr.op, ST_OK);
                end

                OP_LINE: begin
                    m_line(int'(tr.a), int'(tr.b), int'(tr.c), int'(tr.d), tr.e[3:0]);
                    push_ack(tr.op, ST_OK);
                end

                OP_RECT: begin
                    m_rect(int'(tr.a), int'(tr.b), int'(tr.c), int'(tr.d), tr.e[3:0]);
                    push_ack(tr.op, ST_OK);
                end

                OP_CHAR: begin
                    m_char(int'(tr.a), int'(tr.b), tr.c, tr.d[3:0]);
                    push_ack(tr.op, ST_OK);
                end

                OP_PUTC: begin
                    m_putc(tr.a);
                    push_ack(tr.op, ST_OK);
                end

                OP_PUTN: begin
                    logic [23:0] d_bytes;
                    byte unsigned ch;
                    d_bytes = dec_rom[tr.a];
                    for (int p = 0; p < 3; p++) begin
                        ch = (p == 0) ? d_bytes[23:16] :
                             (p == 1) ? d_bytes[15:8]  : d_bytes[7:0];
                        if (ch == 8'd0) break;
                        m_putc(ch);
                    end
                    push_ack(tr.op, ST_OK);
                end

                OP_COLOR: begin
                    fg = tr.a[3:0];
                    push_ack(tr.op, ST_OK);
                end

                OP_CURSOR: begin
                    cx = tr.a;
                    cy = tr.b;
                    push_ack(tr.op, ST_OK);
                end

                OP_FLIP: begin
                    for (int k = 0; k < NPIX; k++) front_fb[k] = back_fb[k];
                    push_ack(tr.op, ST_OK);
                end

                OP_TILE: begin
                    if (tr.a < 8'h30) begin
                        push_ack(tr.op, ST_BAD_TILE);
                    end else begin
                        byte unsigned tidx = tr.a - 8'h30;
                        tile_mem[tidx] = tr.b;
                        m_rect(int'(tidx[3:0]) * 4, int'(tidx[7:4]) * 4, 4, 4, tile_rom[tr.b]);
                        push_ack(tr.op, ST_OK);
                    end
                end

                OP_TFILL: begin
                    if (tr.a < 8'h30) begin
                        push_ack(tr.op, ST_BAD_TILE);
                    end else begin
                        byte unsigned tidx = tr.a - 8'h30;
                        int c0 = int'(tidx[3:0]);
                        int r0 = int'(tidx[7:4]);
                        int c1 = (c0 + int'(tr.b) > 16) ? 16 : (c0 + int'(tr.b));
                        int r1 = (r0 + int'(tr.c) > 13) ? 13 : (r0 + int'(tr.c));
                        for (int rr = r0; rr < r1; rr++) begin
                            for (int cc = c0; cc < c1; cc++) begin
                                tile_mem[rr * 16 + cc] = tr.d;
                                m_rect(cc * 4, rr * 4, 4, 4, tile_rom[tr.d]);
                            end
                        end
                        push_ack(tr.op, ST_OK);
                    end
                end

                OP_TDUMP: begin
                    for (int k = 0; k < NTILES; k++) exp_q.push_back(tile_mem[k]);
                end

                OP_SETMODE: begin
                    dbl = tr.a[0];
                    push_ack(tr.op, ST_OK);
                end

                OP_DUMP: begin
                    for (int k = 0; k < NPIX; k += 2)
                        exp_q.push_back({front_fb[k], front_fb[k + 1]});
                end

                default: push_ack(tr.op, ST_BAD_OP);
            endcase
        endfunction

        // Check every byte arriving from DUT RsTx against golden queue
        function void write_rsp(byte unsigned actual);
            byte unsigned exp;
            if (exp_q.size() == 0) begin
                mismatches++;
                `uvm_error("SB_EXTRA", $sformatf("Unexpected extra TX byte 0x%02h", actual))
                return;
            end
            exp = exp_q.pop_front();
            bytes_checked++;
            if (actual !== exp) begin
                mismatches++;
                `uvm_error("SB_MISMATCH", $sformatf(
                    "Byte #%0d mismatch: got 0x%02h, expected 0x%02h", bytes_checked, actual, exp))
            end
        endfunction

        function void check_phase(uvm_phase phase);
            super.check_phase(phase);
            if (exp_q.size() != 0) begin
                `uvm_error("SB_UNDERRUN", $sformatf(
                    "%0d expected TX bytes never received from DUT", exp_q.size()))
            end
        endfunction

        function void report_phase(uvm_phase phase);
            `uvm_info("SB", $sformatf(
                "Commands=%0d | Checked Bytes=%0d | Mismatches=%0d",
                cmds_checked, bytes_checked, mismatches), UVM_NONE)
        endfunction
    endclass

    // =========================================================================
    // Environment
    // =========================================================================
    class oos8_env extends uvm_env;
        `uvm_component_utils(oos8_env)

        oos8_agent      agt;
        oos8_scoreboard sb;
        oos8_coverage   cov;

        function new(string name, uvm_component parent);
            super.new(name, parent);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            agt = oos8_agent::type_id::create("agt", this);
            sb  = oos8_scoreboard::type_id::create("sb", this);
            cov = oos8_coverage::type_id::create("cov", this);
        endfunction

        function void connect_phase(uvm_phase phase);
            super.connect_phase(phase);
            agt.drv.req_ap.connect(sb.req_imp);
            agt.drv.req_ap.connect(cov.analysis_export);
            agt.mon.rsp_byte_ap.connect(sb.rsp_imp);
        endfunction
    endclass

    // =========================================================================
    // Base Sequence Helper
    // =========================================================================
    class oos8_base_seq extends uvm_sequence #(oos8_seq_item);
        `uvm_object_utils(oos8_base_seq)

        function new(string name = "oos8_base_seq");
            super.new(name);
        endfunction

        task send_cmd(
            byte unsigned op,
            byte unsigned a = 0, byte unsigned b = 0, byte unsigned c = 0,
            byte unsigned d = 0, byte unsigned e = 0,
            bit bad_csum = 0, int unsigned noise = 0, bit burst = 0
        );
            oos8_seq_item tr = oos8_seq_item::type_id::create("tr");
            start_item(tr);
            tr.op            = op;
            tr.a             = a;
            tr.b             = b;
            tr.c             = c;
            tr.d             = d;
            tr.e             = e;
            tr.bad_csum      = bad_csum;
            tr.leading_noise = noise;
            tr.burst_mode    = burst;
            finish_item(tr);
        endtask
    endclass

    // =========================================================================
    // Directed Sequence: All 16 Opcodes + Errors + Scroll + Snake Tile Frame
    // =========================================================================
    class oos8_directed_seq extends oos8_base_seq;
        `uvm_object_utils(oos8_directed_seq)
        function new(string name = "oos8_directed_seq"); super.new(name); endfunction

        task body();
            `uvm_info("SEQ", "Running directed all-opcodes + Snake + error sequence", UVM_LOW)
            send_cmd(OP_NOP, 0, 0, 0, 0, 0, 0, 2);              // leading noise + NOP
            send_cmd(OP_CLEAR, 8'h01);                          // clear back_mem to colour 1
            send_cmd(OP_PIXEL, 8'd0, 8'd0, 8'h0F);              // corner pixel
            send_cmd(OP_PIXEL, 8'd63, 8'd51, 8'h0E);            // opposite corner
            send_cmd(OP_PIXEL, 8'd70, 8'd10, 8'h0C);            // clipped off-screen pixel
            // Bresenham lines across multiple octants
            send_cmd(OP_LINE, 8'd2,  8'd2,  8'd30, 8'd12, 8'h0A);
            send_cmd(OP_LINE, 8'd30, 8'd40, 8'd5,  8'd8,  8'h0B);
            send_cmd(OP_LINE, 8'd10, 8'd45, 8'd10, 8'd3,  8'h0C);
            send_cmd(OP_LINE, 8'd60, 8'd25, 8'd4,  8'd25, 8'h0D);
            send_cmd(OP_RECT, 8'd16, 8'd16, 8'd12, 8'd8,  8'h09);
            send_cmd(OP_CHAR, 8'd4,  8'd30, "A",   8'h0E);
            // Terminal PUTC + PUTN + scroll test
            send_cmd(OP_COLOR, 8'h0F);
            send_cmd(OP_CURSOR, 8'd56, 8'd42);
            send_cmd(OP_PUTC, "Z");
            send_cmd(OP_PUTN, 8'd255);                          // 3-digit wrap + scroll
            send_cmd(OP_PUTC, 8'd10);                           // newline scroll
            send_cmd(OP_PUTN, 8'd7);                            // 1-digit
            send_cmd(OP_PUTN, 8'd42);                           // 2-digit
            // Flip and verify full 1,664-byte DUMP
            send_cmd(OP_FLIP);
            send_cmd(OP_DUMP);
            // Error handling checks
            send_cmd(OP_RECT, 8'd1, 8'd1, 8'd5, 8'd5, 8'h07, 1'b1); // bad checksum (status 2)
            send_cmd(8'h55);                                        // unknown op (status 1)
            send_cmd(OP_TILE, 8'h2F, 8'h02);                        // invalid tile addr (status 3)
            send_cmd(OP_TFILL, 8'h10, 8'd2, 8'd2, 8'h01);           // invalid tfill addr (status 3)
            // Snake arena via TFILL + TILE + TDUMP + DUMP
            send_cmd(OP_CLEAR, 8'h00);
            send_cmd(OP_TFILL, 8'h30, 8'd16, 8'd1, 8'hFF);      // top border
            send_cmd(OP_TFILL, 8'hF0, 8'd16, 8'd1, 8'hFF);      // bottom border
            send_cmd(OP_TILE,  8'h64, 8'h01);                   // snake body
            send_cmd(OP_TILE,  8'h65, 8'h02);                   // snake head
            send_cmd(OP_TILE,  8'h6A, 8'hF0);                   // apple
            send_cmd(OP_FLIP);
            send_cmd(OP_TDUMP);
            send_cmd(OP_DUMP);
            // Single-buffered ASYNC mode check (draws straight into front_mem without FLIP)
            send_cmd(OP_SETMODE, 8'd0);
            send_cmd(OP_TILE, 8'h75, 8'h03);
            send_cmd(OP_DUMP);
            send_cmd(OP_SETMODE, 8'd1);
        endtask
    endclass

    // =========================================================================
    // Burst Sequence: Back-to-Back Commands Exercising RX/TX FIFO Backpressure
    // =========================================================================
    class oos8_burst_seq extends oos8_base_seq;
        `uvm_object_utils(oos8_burst_seq)
        function new(string name = "oos8_burst_seq"); super.new(name); endfunction

        task body();
            `uvm_info("SEQ", "Running 8-command zero-gap burst backpressure sequence", UVM_LOW)
            send_cmd(OP_CLEAR, 8'h00, 0, 0, 0, 0, 0, 0, 1'b1);
            send_cmd(OP_TILE,  8'h52, 8'h01, 0, 0, 0, 0, 0, 1'b1);
            send_cmd(OP_TILE,  8'h53, 8'h01, 0, 0, 0, 0, 0, 1'b1);
            send_cmd(OP_TILE,  8'h54, 8'h02, 0, 0, 0, 0, 0, 1'b1);
            send_cmd(OP_LINE,  8'd0,  8'd51, 8'd63, 8'd0, 8'h0C, 0, 0, 1'b1);
            send_cmd(OP_RECT,  8'd20, 8'd20, 8'd10, 8'd10, 8'h0A, 0, 0, 1'b1);
            send_cmd(OP_FLIP,  0, 0, 0, 0, 0, 0, 0, 1'b1);
            send_cmd(OP_DUMP,  0, 0, 0, 0, 0, 0, 0, 1'b0);
        endtask
    endclass

    // =========================================================================
    // Constrained-Random Sequence
    // =========================================================================
    class oos8_random_seq extends oos8_base_seq;
        `uvm_object_utils(oos8_random_seq)
        int unsigned num_cmds = 40;

        function new(string name = "oos8_random_seq"); super.new(name); endfunction

        task body();
            oos8_seq_item tr;
            `uvm_info("SEQ", $sformatf("Running %0d constrained-random commands", num_cmds), UVM_LOW)
            for (int k = 0; k < num_cmds; k++) begin
                tr = oos8_seq_item::type_id::create($sformatf("rnd_%0d", k));
                start_item(tr);
                if (!tr.randomize()) `uvm_fatal("RND", "Randomisation failed")
                finish_item(tr);
            end
            send_cmd(OP_FLIP);
            send_cmd(OP_TDUMP);
            send_cmd(OP_DUMP);
        endtask
    endclass

    // =========================================================================
    // Top-Level UVM Test
    // =========================================================================
    class oos8_full_test extends uvm_test;
        `uvm_component_utils(oos8_full_test)

        oos8_env   env;
        uart_vif_t vif;

        function new(string name, uvm_component parent);
            super.new(name, parent);
        endfunction

        function void build_phase(uvm_phase phase);
            super.build_phase(phase);
            env = oos8_env::type_id::create("env", this);
            if (!uvm_config_db#(uart_vif_t)::get(this, "", "vif", vif))
                `uvm_fatal("NOVIF", "Failed to get vif in test")
        endfunction

        task run_phase(uvm_phase phase);
            oos8_directed_seq dir_seq;
            oos8_burst_seq    bst_seq;
            oos8_random_seq   rnd_seq;
            int unsigned      guard;

            phase.raise_objection(this);

            dir_seq = oos8_directed_seq::type_id::create("dir_seq");
            bst_seq = oos8_burst_seq::type_id::create("bst_seq");
            rnd_seq = oos8_random_seq::type_id::create("rnd_seq");

            dir_seq.start(env.agt.sqr);
            bst_seq.start(env.agt.sqr);
            rnd_seq.start(env.agt.sqr);

            // Wait for every expected UART byte (including final 1664B DUMP) to drain
            guard = 0;
            while (!env.sb.is_drained() && guard < 300_000) begin
                @(posedge vif.clk);
                guard++;
            end
            repeat (100) @(posedge vif.clk);

            phase.drop_objection(this);
        endtask
    endclass
endpackage