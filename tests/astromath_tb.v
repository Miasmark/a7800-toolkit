// A testbench for the AstroCart math unit's RTL (astromath.v, not part of this toolkit: see
// tools/astromath.py). It plays a list of operations and prints what the unit answers:
//
//   ops file, one per line:  0 OFF VAL  a write    -> nothing printed
//                            1 OFF 0    a 6502 read (steps the generator) -> "R OFF VAL"
//                            2 0 0      all 32 registers, without side effects -> "S <64 hex>"
//
// Each write is followed by 400 clocks, far more than the unit's slowest answer needs (the trig
// block, about 85). Run by `python tools/astromath.py --rtl astromath.v`.
`timescale 1ns / 1ps
module astromath_tb;
    reg clk = 0, rst_n = 0, we = 0, rd_evt = 0;
    reg [4:0] waddr = 0, raddr = 0;
    reg [3:0] raddr_evt = 0;
    reg [7:0] wdata = 0;
    wire [7:0] rdata;
    integer fd, n, op, off, val, i;
    reg [8*80-1:0] path;

    astromath unit (.clk(clk), .rst_n(rst_n), .we(we), .waddr(waddr), .wdata(wdata),
                    .rd_evt(rd_evt), .raddr_evt(raddr_evt), .raddr(raddr), .rdata(rdata));

    always #5 clk = ~clk;

    task tick; begin @(posedge clk); #1; end endtask

    initial begin
        if (!$value$plusargs("ops=%s", path)) begin $display("no +ops="); $finish; end
        fd = $fopen(path, "r");
        repeat (4) tick;
        rst_n = 1;
        repeat (400) tick;
        while (!$feof(fd)) begin
            n = $fscanf(fd, "%d %h %h\n", op, off, val);
            if (n == 3) begin
                if (op == 0) begin
                    waddr = off; wdata = val; we = 1; tick; we = 0;
                    repeat (400) tick;
                end else if (op == 1) begin
                    raddr = off; #1;
                    $display("R %02x %02x", off, rdata);
                    if (off[4]) begin rd_evt = 1; raddr_evt = off[3:0]; end
                    tick; rd_evt = 0;
                    repeat (4) tick;
                end else begin
                    $write("S ");
                    for (i = 0; i < 32; i = i + 1) begin raddr = i; #1; $write("%02x", rdata); end
                    $write("\n");
                end
            end
        end
        $finish;
    end
endmodule
