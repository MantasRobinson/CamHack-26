; OOS-8 v0.1.1 Add Two Inputs
; Reads two input bytes via IN, adds them, outputs the sum, and halts.
        IN              ; A = first input byte
        STORE first
        IN              ; A = second input byte
        ADD   first     ; A = second + first
        OUT
        HALT
first:  .byte 0
