; OOS-8 v0.1.1 Fibonacci Sequence Generator
; Outputs: 1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233
; Halts cleanly via JC before 8-bit unsigned overflow (233 + 144 > 255).
        LOAD  b         ; A = F(1) = 1
loop:   OUT             ; emit current Fibonacci number
        ADD   a         ; A = b + a (sets C=1 if > 255)
        JC    done      ; stop before 8-bit overflow
        STORE tmp       ; tmp = next
        LOAD  b         ; a = b
        STORE a
        LOAD  tmp       ; b = next (leave b in A for next OUT)
        STORE b
        JMP   loop
done:   HALT
a:      .byte 0
b:      .byte 1
tmp:    .byte 0
