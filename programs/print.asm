; Print a string (OoS-8 v0.1). "!print HELLO" in Twitch chat; each character goes to
; Strava in ASCII mode, and the newline at the end uploads the line as one run.
; The ISA has no pointers, so this is self-modifying code: the program adds 1 to the
; address inside its own LOAD instruction (memory address 1) on the Maps ALU each pass.
; The LOAD must stay at address 0 so its operand is at address 1.
loop:   LOAD  msg       ; A = next character (this operand is rewritten every pass)
        SUBI  0         ; sets Z at the 0 terminator (LOAD doesn't set flags)
        JZ    done
        OUT             ; character to Strava
        LOAD  1         ; A = the LOAD's operand: the address of this character
        ADDI  1         ; next address, on Google Maps
        STORE 1         ; write it back into the LOAD instruction
        JMP   loop
done:   HALT
msg:    .byte 72, 73, 10, 0
