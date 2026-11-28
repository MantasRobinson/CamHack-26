; OOS-8 v0.1.1 Dynamic Countdown from Input
; Reads starting count from IN, outputs N down to 0, and halts.
        IN              ; A = starting value (IN does not modify Z flag)
loop:   OUT             ; output current count
        SUBI  0         ; update Z flag to test whether A == 0
        JZ    done
        SUBI  1         ; A = A - 1
        JMP   loop
done:   HALT
