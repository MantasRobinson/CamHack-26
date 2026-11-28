; Guess the number (OoS-8 v0.1). Viewers guess with "!guess N" in Twitch chat.
; Every hint is drawn on Strava:
;   1    = go higher (your guess was too low)
;   0    = go lower  (your guess was too high)
;   then on a win: the secret number, followed by how many guesses it took.
; The secret (2..99) is written into the program when the game starts.
start:  IN              ; A = next guess from chat (CPU waits here)
        STORE guess
        LOAD  tries     ; tries = tries + 1, on the Maps ALU
        ADDI  1
        STORE tries
        LOAD  secret
        SUB   guess     ; secret - guess: Z if equal, C (borrow) if secret < guess
        JZ    win
        JC    lower
        LOADI 1         ; secret > guess: go higher
        OUT
        JMP   start
lower:  LOADI 0         ; secret < guess: go lower
        OUT
        JMP   start
win:    LOAD  secret
        OUT
        LOAD  tries
        OUT
        HALT
secret: .byte 42
guess:  .byte 0
tries:  .byte 0
