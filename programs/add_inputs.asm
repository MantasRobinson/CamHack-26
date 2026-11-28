; Read two numbers from the input (YouTube chat), output their sum.
        IN              ; A = first number
        STORE tmp
        IN              ; A = second number
        ADD tmp         ; A = second + first
        OUT
        HALT
tmp:    .byte 0
