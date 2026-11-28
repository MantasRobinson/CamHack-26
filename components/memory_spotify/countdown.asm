; OOS-8 v0.1.1 Countdown Program
; Loads 5, outputs 5..0, and halts.
        LOAD five
loop:   OUT
        SUB  one
        JZ   done
        JMP  loop
done:   OUT
        HALT
five:   .byte 5
one:    .byte 1
