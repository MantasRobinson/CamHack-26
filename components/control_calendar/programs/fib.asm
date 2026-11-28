; Fibonacci: 14 terms, 0 to 233, on the output port.
        LDI R0, 0x00    ; a
        LDI R1, 0x01    ; b
        LDI R2, 0x0E    ; term counter
        LDI R3, 0x01    ; constant 1
loop:   OUT R0          ; 0x04
        ST  R1, 0x08    ; tmp = b
        ADD R1, R0      ; b = a + b
        LD  R0, 0x08    ; a = tmp
        SUB R2, R3      ; counter - 1
        JZ  done
        JMP loop
done:   HLT             ; 0x0B
