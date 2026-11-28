; Count down from 5 to 0, sending each value to the output device.
start:  LOAD five       ; A = 5
loop:   OUT             ; send A to Strava
        SUB one         ; A = A - 1, via the Sheets ALU (sets Z)
        JZ done         ; reached 0?
        JMP loop
done:   OUT             ; send the final 0
        HALT

five:   .byte 5
one:    .byte 1
