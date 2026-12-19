from collections.abc import Generator, Iterator, Sequence
from enum import Enum
from functools import cache
from itertools import chain
from random import shuffle
from typing import ParamSpec, TypeVar

from rust_dlx_lib import DlxSolver
# from py_dlx_solver import DlxSolver

from pads import PadsBase, PadsDublin, PadsEdges
from shapes import Shapes
from time_guard import time_guard

PieceSpec = tuple[PadsBase, int]
PieceAssignment = tuple[int, PadsBase, int, str]
HintSpec = PieceAssignment
SolutionSpec = Sequence[PieceAssignment]

P = ParamSpec("P")
R = TypeVar("R")


class Orientations(Enum):
    R0 = (1, 0)
    R1 = (1, 12)
    R2 = (1, 8)
    R3 = (1, 4)
    F0 = (-1, 4)
    F1 = (-1, 8)
    F2 = (-1, 12)
    F3 = (-1, 0)

    def __init__(self, direction: int, offset: int) -> None:
        self._indexes = [(offset + direction * i) % 16 for i in range(16)]
        self._direction = direction
        self._offset = offset

    def apply_to(self, edge: list[int]) -> Iterator[int]:
        return (edge[i] for i in self._indexes)

    def rotate(self, k):
        sign = self._direction
        return Orientations((sign, (self._offset - sign * k * 4) % 16))


@cache
def get_edge(pad: PadsBase, index: int) -> list[int]:
    """Returns the edge of the piece with given index of given pad"""
    c = str(index)
    lines = pad.value.splitlines()
    row_min = next(i for i, row in enumerate(lines) if c in row)
    row_max = row_min + 4
    col_min = min(next(j for j, v in enumerate(row) if v == c) for row in lines[row_min: row_max + 1])
    col_max = col_min + 4
    return list(chain(
        (int(lines[row_min][i] == c) for i in range(col_min, col_max)),
        (int(lines[i][col_max] == c) for i in range(row_min, row_max)),
        (int(lines[row_max][i] == c) for i in range(col_max, col_min, -1)),
        (int(lines[i][col_min] == c) for i in range(row_max, row_min, -1)),
    ))


def print_edge(edge):
    symbols = ['   ', ' ┌─', '─┐ ', '───', ' └─', ' │ ', '─┼─', '─┘ ']

    e = edge
    # @formatter:off
    m = [
        [0,     0,     0,     0,    0,    0, 0],
        [0,  e[0],  e[1],  e[2], e[3], e[4], 0],
        [0, e[15],     1,     1,    1, e[5], 0],
        [0, e[14],     1,     1,    1, e[6], 0],
        [0, e[13],     1,     1,    1, e[7], 0],
        [0, e[12], e[11], e[10], e[9], e[8], 0],
        [0,     0,     0,     0,    0,    0, 0],
    ]
    # @formatter:on

    def c(i, j):
        n = int(''.join(str(m[i - di][j - dj]) for di in (1, 0) for dj in (1, 0)), 2)
        k = n if n <= 7 else 15 ^ n
        return symbols[k]

    for index in range(1, 7):
        print(''.join(c(index, j) for j in range(7))[1:].rstrip())


def get_shape_slots(
    tiles: list[tuple[int, int, int, int]],
    tack_stitches: list[tuple[int, int]] | None = None,
) -> list[int]:
    """
    Returns a list of length 16 * len(tiles). The 16 slots of tile n are in this list's slice [16 * n: 16 * (n + 1)]
    Consecutive values starting at 0 are assigned to the tile slots such that the same value is assigned to two slots
    iff they overlap.
    """
    num_tiles = len(tiles)
    slots_ = list(range(num_tiles * 16))

    def find(i: int) -> int:
        if slots_[i] == i:
            return i
        root = find(slots_[i])
        slots_[i] = root
        return root

    def union(i: int, j: int) -> None:
        i = find(i)
        j = find(j)
        if i != j:
            slots_[i] = j

    for tile1, neighbors in enumerate(tiles):
        for edge1, tile2 in enumerate(neighbors):
            if tile2 > tile1:
                edge2 = next((i for i, v in enumerate(tiles[tile2]) if v == tile1), None)
                for i in range(5):
                    slot1 = 16 * tile1 + (4 * edge1 + i) % 16
                    slot2 = 16 * tile2 + (4 * edge2 + 4 - i) % 16
                    union(slot1, slot2)
    if tack_stitches:
        for s1, s2 in tack_stitches:
            union(s1, s2)

    # Ensure all parents are roots
    for i in range(len(slots_)):
        find(i)

    # Ensure consecutive numbering starting at 0
    renumber = {n: i for i, n in enumerate(set(slots_))}

    return [renumber[n] for n in slots_]


def filter_pieces(
    shape: list[tuple[int, int, int, int]],
    pieces: Sequence[PieceSpec],
    hints: list[HintSpec] | None = None,
    tack_stitches: list[tuple[int, int]] | None = None,
) -> Generator[tuple[PieceSpec], None, None]:
    hints = hints or []
    slots = get_shape_slots(shape, tack_stitches)
    num_tiles = len(shape)
    corners = {slots[tile * 16 + i] for tile in range(num_tiles) for i in range(0, 16, 4)}
    num_corners = len(corners)
    piece_map = {(pad, index): (sum(i for i in edge[0::4]), sum(i for i in edge[2::4]), sum(i for i in edge[1::2]))
                 for pad, index in pieces for edge in (get_edge(pad, index),)}
    # cubit totals contributed by hints
    hints_cubits = tuple(sum(piece_map[(pad, index)][i] for _, pad, index, _ in hints) for i in range(3))

    target_pieces = num_tiles - len(hints)
    target_corners = num_corners - hints_cubits[0]
    target_mid = 2 * num_tiles - hints_cubits[1]
    target_other = 4 * num_tiles - hints_cubits[2]
    pieces_in_hints = {(pad, index) for _, pad, index, _ in hints}
    pieces = [piece for piece in pieces if piece not in pieces_in_hints]
    n = len(pieces)
    # noinspection PyArgumentList
    cs, ms, os = zip(*(piece_map[p] for p in pieces), strict=True)
    # Optional: reorder 'pieces' by a heuristic (e.g., descending c+m+o)
    order = sorted(range(n), key=lambda i: (cs[i] + ms[i] + os[i]), reverse=True)
    pieces = [pieces[i] for i in order]
    cs = [cs[i] for i in order]
    ms = [ms[i] for i in order]
    os = [os[i] for i in order]

    # Suffix sums for reachability pruning (upper bounds)
    sc = [0] * (n + 1)
    sm = [0] * (n + 1)
    so = [0] * (n + 1)
    for i in range(n - 1, -1, -1):
        sc[i] = sc[i + 1] + cs[i]
        sm[i] = sm[i + 1] + ms[i]
        so[i] = so[i + 1] + os[i]

    dead = set()  # memo of dead states

    def dfs(i: int, k: int, c: int, m: int, o: int, chosen: tuple) -> Iterator[tuple]:
        state = (i, k, c, m, o)
        if state in dead:
            return

        # success
        if k == target_pieces:
            if c == target_corners and m == target_mid and o == target_other:
                yield chosen
            else:
                dead.add(state)
            return

        # out or not enough remaining
        if i == n or n - i < target_pieces - k:
            dead.add(state)
            return

        # overshoot
        if c > target_corners or m > target_mid or o > target_other:
            dead.add(state)
            return

        # unreachable even taking everything left
        if c + sc[i] < target_corners or m + sm[i] < target_mid or o + so[i] < target_other:
            dead.add(state)
            return

        found = False

        # include
        for sol in dfs(i + 1, k + 1, c + cs[i], m + ms[i], o + os[i], chosen + (pieces[i],)):
            found = True
            yield sol

        # skip
        for sol in dfs(i + 1, k, c, m, o, chosen):
            found = True
            yield sol

        if not found:
            dead.add(state)

    yield from dfs(0, 0, 0, 0, 0, tuple())


class Problem:

    def __init__(
        self,
        shape: list[tuple[int, int, int, int]],
        pieces: Sequence[PieceSpec],
        hints: list[HintSpec],
        tack_stitches: list[tuple[int, int]],
    ) -> None:
        self._num_tiles: int = len(shape)
        self._pieces: Sequence[PieceSpec] = pieces
        self._slots: list[int] = get_shape_slots(shape, tack_stitches)
        self._hints: list[HintSpec] = hints
        self._rows: list[list[int]] = []
        self._row_mapping: dict[PieceAssignment, int] = {}
        pieces = [p for p in self._pieces]
        shuffle(pieces)
        slots_len = max(self._slots) + 1
        row_index = 0
        row_len = slots_len + len(self._pieces)
        for tile in range(self._num_tiles):
            hint = next((h for h in self._hints if h[0] == tile), None)
            _, hint_pad, hint_index, hint_orientation = hint if hint else (None, None, None, None)
            for piece_column, (pad, index) in enumerate(pieces, start=slots_len):
                if hint is not None and (pad, index) != (hint_pad, hint_index):
                    continue
                edge = get_edge(pad, index)
                rows_for_piece = set()
                for orientation in Orientations:
                    if hint is not None and orientation.name != hint_orientation:
                        continue
                    row = self._make_row(row_len, tile, orientation.apply_to(edge), piece_column)
                    if row in rows_for_piece:
                        continue
                    rows_for_piece.add(row)
                    self._rows.append(list(row))
                    self._row_mapping[(tile, pad, index, orientation.name)] = row_index
                    row_index += 1
        self._shuffle_rows()
        self._clues = [self._row_mapping[hint] for hint in self._hints]

    def _make_row(self, row_len, tile, edge, piece_column):
        row = [0] * row_len
        for i, cubit in enumerate(edge):
            if cubit == 1:
                row[self._slots[tile * 16 + i]] = 1
        row[piece_column] = 1
        return tuple(row)

    def _shuffle_rows(self):
        row_permutation = list(range(len(self._rows)))
        shuffle(row_permutation)
        rows = self._rows.copy()
        row_mapping_ = {}
        for t, i in self._row_mapping.items():
            j: int = row_permutation[i]
            rows[j] = self._rows[i]
            row_mapping_[t] = j
        self._rows = rows
        self._row_mapping = row_mapping_

    def solve(self) -> Iterator[SolutionSpec]:
        solver = DlxSolver(rows=self._rows, clues=self._clues)
        for solution in solver:
            inv_row_mapping = {v: k for k, v in self._row_mapping.items()}
            yield sorted(inv_row_mapping[i] for i in solution)


def solve(
    shape: list[tuple[int, int, int, int]],
    pieces: Sequence[PieceSpec],
    hints: list[HintSpec] | None = None,
    tack_stitches: list | None = None,
) -> Iterator[SolutionSpec]:
    pieces_ = pieces
    hints_ = hints or []

    if len(pieces_) > len(shape):
        hint_pieces = [(pad, index) for (_, pad, index, _) in hints_]
        piece_subsets: Generator[tuple[PieceSpec], None, None] = filter_pieces(
            shape,
            pieces_,
            hints=hints_,
            tack_stitches=tack_stitches,
        )
        for piece_subset in piece_subsets:
            yield from Problem(
                shape,
                list(piece_subset) + hint_pieces,
                hints_,
                tack_stitches or []
            ).solve()
    else:
        yield from Problem(shape, pieces_, hints_, tack_stitches or []).solve()


def solve_one(
    shape: list[tuple[int, int, int, int]],
    pieces: Sequence[PieceSpec],
    hints: list[HintSpec] | None = None,
    tack_stitches: list | None = None,
) -> SolutionSpec:
    @time_guard()
    def _solve_one():
        return next(solve(shape, pieces, hints, tack_stitches))

    for _ in range(6):
        try:
            return _solve_one()
        except TimeoutError:
            continue
    raise TimeoutError("Failed to solve within the allowed attempts")


def print_solution(solution):
    for tile, pad, index, orientation_str in solution:
        print(f"Tile {tile}: {pad}[{index}]/{orientation_str}")
        orientation = Orientations[orientation_str]
        print_edge(list(orientation.apply_to(get_edge(pad, index))))
        print()


if __name__ == '__main__':
    # import cProfile
    # from pstats import SortKey

    def count(pieces, color):
        return tuple(sorted(n for p, n in pieces if p.name == color))


    def main() -> None:
        pieces = [(pad, i) for pad in PadsDublin for i in range(2, 7)] + [(PadsEdges.YELLOW, i) for i in range(1, 7)]
        hints = [(i, PadsEdges.YELLOW, i + 1, 'R0') for i in range(6)]
        hint_pieces = [(PadsEdges.YELLOW, i) for i in range(1, 7)]
        shape = Shapes.PRISM_3x2x2.value
        piece_subsets = filter_pieces(shape, pieces, hints)
        pieces_set = set()


        for piece_subset in piece_subsets:
            solution = next((solve(shape, list(piece_subset) + hint_pieces, hints=hints)), None)
            if solution:
                pieces_set.add(tuple(count(piece_subset, color) for color in ('BLUE', 'RED', 'YELLOW', 'GREEN', 'PURPLE', 'PINK')))
        for p in pieces_set:
            print(p)


    # cProfile.run('main()', sort=SortKey.CUMULATIVE)
    main()
