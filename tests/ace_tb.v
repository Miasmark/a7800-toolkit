// Drives the AstroCart MiSTer core's rtl/cart.sv as an SN Cart ("ACE": v4 mapper byte 5, 512K)
// for tools/boards.py's --ace-rtl check. The ROM and the cartridge RAM answer with a hash of
// the address they are given, so a read shows both where the board sent it and what the
// board did to the byte on the way out. One line per operation, hex:
//   0 ADDR DATA   a CPU write
//   1 ADDR 0      a read: prints "R rom_address cartram_addr dout dout_oe covox_r"
// cart.sv needs two changes Icarus can take (whole-array assignments written out element
// by element) and stubs for its sound chips; boards.ace_rtl makes both.
`timescale 1ns/1ps
module ace_tb;
	reg clk = 0, pclk0 = 0, pclk1 = 0, reset = 1, rw = 1;
	reg [15:0] a = 16'h0000;
	reg [7:0] d = 8'h00;
	wire [24:0] rom_address;
	wire [17:0] cartram_addr;
	wire [7:0] dout, dout_oe, aud_cmd_data, cartram_wrdata;
	wire [15:0] covox_r, covox_l, pokey_audio_r, pokey_audio_l, minnie_audio, ym_audio_r,
	            ym_audio_l, sn_audio;
	wire hsc_ram_cs, cart_read, external_audio, cartram_wr, cartram_rd, aud_cmd_valid, IRQ_n;
	wire [31:0] rh = rom_address * 32'h9E3779B1;
	wire [31:0] mh = cartram_addr * 32'h85EBCA6B;

	cart dut(
		.clk_sys(clk), .clk_vid(clk), .pclk0(pclk0), .pclk1(pclk1),
		.address_in(a), .din(d), .halt_n(1'b1), .cpu_owns_bus(1'b1), .math_en(1'b0),
		.rom_din(rh[20:13]), .cart_flags(16'h0000), .cart_mapper(8'd5),
		.cart_size(32'h00080000), .cart_save(8'd0), .cart_cs(1'b1), .rw(rw), .reset(reset),
		.hsc_en(1'b0), .hsc_ram_din(8'd0), .cart_xm(8'd0), .ps2_key(11'd0),
		.pokey_irq_en(1'b0), .aud_cmd_valid(aud_cmd_valid), .aud_cmd_data(aud_cmd_data),
		.minnie_en(1'b0), .minnie_alt(1'b0), .cartram_data(mh[20:13]),
		.IRQ_n(IRQ_n), .dout(dout), .dout_oe(dout_oe), .hsc_ram_cs(hsc_ram_cs),
		.cart_read(cart_read), .pokey_audio_r(pokey_audio_r), .pokey_audio_l(pokey_audio_l),
		.minnie_audio(minnie_audio), .ym_audio_r(ym_audio_r), .ym_audio_l(ym_audio_l),
		.covox_r(covox_r), .covox_l(covox_l), .sn_audio(sn_audio),
		.external_audio(external_audio), .rom_address(rom_address),
		.cartram_addr(cartram_addr), .cartram_wr(cartram_wr), .cartram_rd(cartram_rd),
		.cartram_wrdata(cartram_wrdata));

	always #5 clk = ~clk;

	task ph0; begin @(negedge clk) pclk0 = 1; @(negedge clk) pclk0 = 0; end endtask
	task ph1; begin @(negedge clk) pclk1 = 1; @(negedge clk) pclk1 = 0; end endtask

	integer f, op, addr, val, n;
	reg [8*256-1:0] path;
	initial begin
		if (!$value$plusargs("ops=%s", path)) begin
			$display("need +ops=FILE");
			$finish;
		end
		repeat (2) @(negedge clk);
		ph0; ph1;
		reset = 0;
		ph1;
		f = $fopen(path, "r");
		while (!$feof(f)) begin
			n = $fscanf(f, "%d %h %h\n", op, addr, val);
			if (n == 3) begin
				a = addr[15:0];
				if (op == 0) begin
					rw = 0; d = val[7:0];
					ph0;
					rw = 1;
					ph1;          // the bank map follows the registers on pclk1
				end else begin
					rw = 1;
					ph1;
					#1 $display("R %07h %05h %02h %02h %04h", rom_address, cartram_addr, dout,
					            dout_oe, covox_r);
				end
			end
		end
		$fclose(f);
		$finish;
	end
endmodule
