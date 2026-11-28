; OOS-8 ISA v1 2D Snake (swipe-controlled variant, program name snake_swipe) (8x8 wrap-around grid, pos = (y << 3) | x, 0x00..0x3F)
; Direction delta bytes from SWIPE_INPUT (Tinder L/R + Instagram Reels U/D):
;   RIGHT = 0x01 (+1)
;   LEFT  = 0xFF (-1 mod 256)
;   DOWN  = 0x08 (+8)
;   UP    = 0xF8 (-8 mod 256)
;
; Registers:
;   R0 = snake head coordinate (init 0x1B = (3, 3))
;   R1 = direction delta byte read via IN
;   R2 = 0x40 (64, 8x8 grid size for toroidal wrap)
;   R3 = 0x80 (128, splits downward overflow 0x40..0x47 from upward underflow 0xF8..0xFF)
; RAM:
;   0x08 = latest snake head position
;   0x09 = latest direction delta received
        LDI R0, 0x1B    ; 0x00: start head at (3, 3)
        LDI R2, 0x40    ; 0x01: grid size 64
        LDI R3, 0x80    ; 0x02: wrap threshold 128
        JMP emit        ; 0x03: emit initial head 0x1B
loop:   IN  R1          ; 0x04: read swipe delta from input latch
        ST  R1, 0x09    ; 0x05: persist last delta in RAM[0x09]
        ADD R0, R1      ; 0x06: head <- (head + delta) mod 256 via Maps ALU
        CMP R0, R2      ; 0x07: head < 0x40? (in-bounds 0x00..0x3F)
        JN  emit        ; 0x08: yes -> store & output
        CMP R0, R3      ; 0x09: head < 0x80? (overflow vs underflow)
        JN  sub64       ; 0x0A: 0x40..0x47 -> subtract 64
        ADD R0, R2      ; 0x0B: 0xF8..0xFF -> add 64 (wraps to 0x38..0x3F)
        JMP emit        ; 0x0C
sub64:  SUB R0, R2      ; 0x0D: 0x40..0x47 -> sub 64 (wraps to 0x00..0x07)
emit:   ST  R0, 0x08    ; 0x0E: save current head in RAM[0x08]
        OUT R0          ; 0x0F: emit head position to display stream
        JMP loop        ; 0x10: next move

; --- Auto-step variant using R3 to hold the previous direction ---
; In ASYNC mode, SWIPE_INPUT automatically repeats the last latched direction
; byte with stale=true so Snake keeps coasting even when no new swipe is queued.
; If running against a source that sends 0x00 when idle, R3 can hold the
; previous direction delta instead (at the cost of dropping the 0x80 split or
; storing constants in RAM 0x0A/0x0B):
;       LDI R3, 0x01    ; default initial direction = RIGHT
;       ...
;       IN  R1          ; read queued delta (0x00 = idle)
;       LDI R2, 0x00
;       CMP R1, R2      ; new swipe queued?
;       JZ  step        ; no -> keep previous direction in R3
;       ST  R1, 0x09
;       LD  R3, 0x09    ; R3 <- new direction
; step: ADD R0, R3      ; advance head in direction R3 via Maps ALU
;
; --- Optional fixed apple / win-tile check ---
;       LDI R2, 0x3F    ; target apple/goal tile (7, 7)
;       CMP R0, R2      ; reached goal?
;       JZ  win
; win:  HLT
