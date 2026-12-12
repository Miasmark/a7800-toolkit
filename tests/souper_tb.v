// Drives souper.v (Osman Celimli's Souper mapper, as the AstroCart MiSTer core carries it in
// rtl/souper.v) from a file of operations, for tools/boards.py's --rtl check. One line each:
//   0 ADDR DATA   a CPU write
//   1 ADDR 0      a CPU read:   prints "R romSel_n ramSel_n mapAddr_7p audCom audReq"
//   2 ADDR 0      a MARIA read: the same, after holding HALT low for two pclk1 edges
// (hex). A read prints what the selects and the bank lines say for that address.
`timescale 1ns/1ps
module souper_tb;
	reg clk = 0, pclk1 = 0, reset = 1, halt_n = 1, rw = 1;
	reg [15:0] a = 16'h0000;
	reg [7:0] d = 8'h00;
	wire romSel_n, ramSel_n, oe_n, wr_n, audReq_n, audReq_logic;
	wire [11:0] mapAddr;
	wire [7:0] audCom;

	souper dut(
		.clk(clk), .pclk1(pclk1), .reset(reset),
		.halt_n(halt_n), .data(d), .rw(rw),
		.addr_15(a[15]), .addr_14(a[14]), .addr_13(a[13]), .addr_12(a[12]),
		.addr_11(a[11]), .addr_10(a[10]), .addr_9(a[9]), .addr_8(a[8]),
		.addr_7(a[7]), .addr_2(a[2]), .addr_1(a[1]), .addr_0(a[0]),
		.romSel_n(romSel_n), .ramSel_n(ramSel_n), .oe_n(oe_n), .wr_n(wr_n),
		.mapAddr_7p(mapAddr), .audCom(audCom), .audReq_n(audReq_n),
		.audReq_logic(audReq_logic));

	always #5 clk = ~clk;

	// one clock with pclk1 high: the edge the board acts on
	task tick; begin
		@(negedge clk) pclk1 = 1;
		@(negedge clk) pclk1 = 0;
	end endtask

	integer f, op, addr, val, n;
	reg [8*256-1:0] path;
	initial begin
		if (!$value$plusargs("ops=%s", path)) begin
			$display("need +ops=FILE");
			$finish;
		end
		repeat (2) @(negedge clk);
		reset = 0;
		f = $fopen(path, "r");
		while (!$feof(f)) begin
			n = $fscanf(f, "%d %h %h\n", op, addr, val);
			if (n == 3) begin
				a = addr[15:0];
				if (op == 0) begin
					halt_n = 1; rw = 0; d = val[7:0];
					tick;
					rw = 1;
				end else begin
					rw = 1;
					halt_n = (op == 1);
					tick;
					if (op == 2) tick;
					#1 $display("R %0d %0d %03h %02h %0d", romSel_n, ramSel_n, mapAddr, audCom,
					            audReq_logic);
					halt_n = 1;
				end
			end
		end
		$fclose(f);
		$finish;
	end
endmodule
