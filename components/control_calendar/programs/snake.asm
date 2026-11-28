; Snake on the OoS-8 (ISA v1).
;
; The board is the GPU's tile map, memory-mapped at 0x30..0xFF and mirrored to Google Sheets: 16 x 13
; tiles, address 0x30 + row*16 + column, so one tile right is +0x01 and one tile down is +0x10.
; Moving is one ADD on the Google Maps ALU, looking ahead (collision) is one LDP from the GPU,
; and drawing is one STP.
;
; Trail trick: each body tile stores the heading the snake left it by (0x01 right, 0xFF left,
; 0x10 down, 0xF0 up). The tail reads its own tile to find where the body goes next, so there is
; no body list in RAM and no length limit. The GPU colours the four headings differently.
;
; IN reads the joystick (Instagram Reels up/down, Discord left/right) as a heading byte. It must
; never be 0x00: the old head is overwritten before the look-ahead, so a zero heading corrupts the
; snake instead of crashing it. R0 is never written, so it stays 0x00: the empty tile.
; Food comes from the Lichess disk: sector k holds the k-th food tile after the first, and 0x00
; ends the list (then you've won). Each food eaten sends the score to Strava.
; tools/snake_seed.py draws the board first (walls, a 3-tile snake heading right, the first food)
; and writes the food list to the disk. Hitting a wall or the snake: the head is drawn on it and
; the machine halts. One step is 16 instructions, 3 of them on the Maps ALU.

HEAD   = 0x08       ; RAM: tile address of the head
TAIL   = 0x09       ; RAM: tile address of the tail
FOODI  = 0x0A       ; RAM: disk sector of the last food placed (0x00 at reset)
SCORE  = 0x0B       ; RAM: food eaten (0x00 at reset)
SECTOR = 0x22       ; MMIO: the disk's sector register
HEADT  = 0x02       ; tile bytes; colours are in docs/interfaces/gpu_sheets.md
FOOD   = 0x03

        LDI R1, 0xA5        ; the seeded snake (row 7): tail 0xA3, body 0xA4, head 0xA5
        ST  R1, HEAD
        LDI R1, 0xA3
        ST  R1, TAIL
loop:   LD  R2, HEAD
        IN  R1              ; R1 = heading (read as late as possible: a later turn still counts)
        STP R2, R1          ; the old head becomes body and remembers the heading
        ADD R2, R1          ; R2 = the tile ahead                  (Google Maps)
        LDP R3, R2          ; R3 = what is on it                   (GPU tile memory)
        LDI R1, HEADT
        STP R2, R1          ; draw the new head straight away
        ST  R2, HEAD        ; then remember it (a RAM write, after the draw)
        CMP R3, R0          ; empty?                               (Google Maps)
        JZ  tail
        LDI R1, FOOD
        CMP R3, R1          ; food?
        JZ  eat
        HLT                 ; a wall or the snake itself: game over
tail:   LD  R2, TAIL
        LDP R1, R2          ; the heading the tail tile remembers
        STP R2, R0          ; erase the tail
        ADD R2, R1          ; the tail follows the body            (Google Maps)
        ST  R2, TAIL
        JMP loop
eat:    LD  R2, SCORE       ; the tail stays put, so the snake grows by one
        LDI R1, 0x01
        ADD R2, R1          ; score + 1                            (Google Maps)
        ST  R2, SCORE
        OUT R2              ; the score, run on Strava
next:   LD  R2, FOODI       ; R1 is still 0x01
        ADD R2, R1          ; the next disk sector                 (Google Maps)
        ST  R2, FOODI
        ST  R2, SECTOR
        DSK R3, 0x00        ; R3 = the food tile stored there      (Lichess)
        CMP R3, R0
        JZ  won             ; 0x00: no food left
        LDP R2, R3
        CMP R2, R0
        JZ  place           ; the tile is free
        JMP next            ; it is under the snake: take the next one
place:  LDI R1, FOOD
        STP R3, R1          ; draw the food
        JMP loop
won:    HLT
