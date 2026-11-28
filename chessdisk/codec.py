"""Bytes <-> chess moves.

Encoding rule (deterministic, so encoder and decoder agree):
  1. At each position, list the *safe* legal moves (moves that don't end the
     game) sorted by UCI string.
  2. If there are n safe moves, the move can carry k = floor(log2(n)) bits.
     Read the next k bits as an index i and play moves[i].
     (n == 1 -> a forced move carrying 0 bits.)
  3. Repeat until all bits are consumed; the last move's spare bits are 0.

So a game is just a bitstream: ~4-5 bits per ply in typical positions.
Decoding replays the game and reads the index of each played move back.
The caller is responsible for framing (knowing how many bytes to read).
"""

from __future__ import annotations

import chess


class SectorFull(Exception):
    """The game reached a position with no safe moves left."""


def safe_moves(board: chess.Board) -> list[chess.Move]:
    """Legal moves that don't end (or let anyone end) the game, sorted by UCI."""
    out = []
    for move in board.legal_moves:
        board.push(move)
        ends_game = (
            board.is_checkmate()
            or board.is_stalemate()
            or board.is_insufficient_material()
            or board.halfmove_clock >= 100  # 50-move rule claimable
            or board.is_repetition(3)
        )
        board.pop()
        if not ends_game:
            out.append(move)
    out.sort(key=lambda m: m.uci())
    return out


def _bits_of(data: bytes):
    for byte in data:
        for shift in range(7, -1, -1):
            yield (byte >> shift) & 1


def encode(data: bytes, board: chess.Board | None = None) -> list[chess.Move]:
    """Encode bytes as a sequence of moves played from `board` (default: start)."""
    board = board.copy() if board else chess.Board()
    bits = list(_bits_of(data))
    pos = 0
    moves: list[chess.Move] = []
    while pos < len(bits):
        options = safe_moves(board)
        if not options:
            raise SectorFull(f"no safe moves after {len(moves)} plies")
        k = len(options).bit_length() - 1
        index = 0
        for _ in range(k):
            index = (index << 1) | (bits[pos] if pos < len(bits) else 0)
            pos += 1
        move = options[index]
        board.push(move)
        moves.append(move)
    return moves


def decode_bits(moves: list[chess.Move], board: chess.Board | None = None):
    """Yield the bits stored in a sequence of moves."""
    board = board.copy() if board else chess.Board()
    for move in moves:
        options = safe_moves(board)
        try:
            index = options.index(move)
        except ValueError:
            raise ValueError(f"move {move.uci()} is not a data move here") from None
        k = len(options).bit_length() - 1
        if index >= (1 << k):
            raise ValueError(f"move {move.uci()} has out-of-range index {index}")
        for shift in range(k - 1, -1, -1):
            yield (index >> shift) & 1
        board.push(move)


def decode(moves: list[chess.Move], nbytes: int | None = None,
           board: chess.Board | None = None) -> bytes:
    """Decode moves back to bytes (truncated to nbytes if given)."""
    out = bytearray()
    acc = count = 0
    for bit in decode_bits(moves, board):
        acc = (acc << 1) | bit
        count += 1
        if count == 8:
            out.append(acc)
            acc = count = 0
            if nbytes is not None and len(out) == nbytes:
                break
    return bytes(out)


def to_pgn_movetext(moves: list[chess.Move], board: chess.Board | None = None) -> str:
    """Moves as PGN movetext in SAN, e.g. '1. e4 e5 2. Nf3 *'."""
    board = board.copy() if board else chess.Board()
    return board.variation_san(moves) + " *" if moves else "*"
