# SPDX-License-Identifier: MIT
"""Exact 0/1 knapsack solver (make.fun knapsack-blitz entry).

Reads the batch in /input/<id>.in, writes one maximum-value line per
case to /output/<id>.out.  Method per case, after dropping unusable
items (weight > W or value 0) and the all-fit shortcut:

* same-weight / same-value pruning (keeps only copies that can appear
  in some optimal set),
* a Pareto-frontier solver (heaviest items first) under a work
  budget, which wins whenever the frontier stays small,
* meet in the middle for small n with a large DP dimension when the
  frontier grows past its budget,
* otherwise a packed-limb (SWAR) DP over the smaller of capacity and
  total value: each DP cell is a 64-bit limb of one big integer, so a
  whole DP row update is a handful of C-implemented big-int ops.
"""

import os
import sys


def swar_cap(items, W):
    """DP over capacities: limb c holds the best value within c."""
    L = W + 1
    full = (1 << (L << 6)) - 1
    ones = full // 0xFFFFFFFFFFFFFFFF
    high = ones << 63
    dp = 0
    cache = {}
    get = cache.get
    prods = {}
    pget = prods.get
    for w, v in items:
        sh = w << 6
        m = get(w)
        if m is None:
            m = full ^ ((1 << sh) - 1)
            cache[w] = m
        p = pget(v)
        if p is None:
            p = v * ones
            prods[v] = p
        cand = ((dp << sh) + p) & m
        # Parallel max(dp, cand): bit 63 of each limb of
        # (dp + 2**63 - cand) is set exactly where dp >= cand, and
        # sel - (sel >> 63) expands it to a limb mask (values stay
        # below 2**63, so bit 63 of the mask is never needed).
        sel = ((dp + high) - cand) & high
        mask = sel - (sel >> 63)
        dp = cand ^ ((dp ^ cand) & mask)
    return (dp >> (W << 6)) & 0xFFFFFFFFFFFFFFFF


def swar_val(items, W, V):
    """DP over values: limb v holds the least weight reaching value v."""
    L = V + 1
    full = (1 << (L << 6)) - 1
    ones = full // 0xFFFFFFFFFFFFFFFF
    high = ones << 63
    inf = 1 << 62
    infones = inf * ones
    dp = infones - inf  # value 0 needs weight 0
    cache = {}
    get = cache.get
    prods = {}
    pget = prods.get
    for w, v in items:
        sh = v << 6
        low = get(v)
        if low is None:
            low = (1 << sh) - 1
            cache[v] = low
        p = pget(w)
        if p is None:
            p = w * ones
            prods[w] = p
        cand = ((dp << sh) + p) & full
        cand = (cand & (full ^ low)) | (infones & low)
        # Parallel min(dp, cand): mask limbs where cand >= dp.
        sel = ((cand + high) - dp) & high
        mask = sel - (sel >> 63)
        dp = cand ^ ((dp ^ cand) & mask)
    mv = memoryview(dp.to_bytes(L << 3, "little")).cast("Q")
    best = inf
    ans = 0
    for val in range(V, -1, -1):
        x = mv[val]
        if x < best:
            best = x
        if best <= W:
            ans = val
            break
    return ans


def mitm(items, W):
    """Horowitz-Sahni meet in the middle with a pruned right half."""
    from bisect import bisect_right

    # Stride split keeps both halves' weight ranges alike.
    right = [(0, 0)]
    for w, v in items[1::2]:
        right += [(x + w, y + v) for x, y in right if x + w <= W]
    right.sort()
    fw = []
    fv = []
    best = -1
    fwa = fw.append
    fva = fv.append
    for w, v in right:
        if v > best:
            fwa(w)
            fva(v)
            best = v
    left = [(0, 0)]
    for w, v in items[0::2]:
        left += [(x + w, y + v) for x, y in left if x + w <= W]
    ans = 0
    br = bisect_right
    for w, v in left:
        tot = v + fv[br(fw, W - w) - 1]
        if tot > ans:
            ans = tot
    return ans


def frontier(items, W, budget):
    """Pareto frontier of nondominated (weight, value) pairs.

    Returns the optimum, or None once the frontier work (the sum of
    frontier sizes over items) passes budget, so the caller can fall
    back to a method whose cost does not depend on the frontier.
    """
    pairs = [(0, 0)]
    work = 0
    for w, v in items:
        work += len(pairs)
        if work > budget:
            return None
        cand = [(x + w, y + v) for x, y in pairs if x + w <= W]
        merged = pairs + cand
        merged.sort()
        npairs = []
        npa = npairs.append
        best = -1
        for x, y in merged:
            if y > best:
                if npairs and npairs[-1][0] == x:
                    npairs[-1] = (x, y)
                else:
                    npa((x, y))
                best = y
        pairs = npairs
    return pairs[-1][1]


def solve(items, W, sum_w, sum_v):
    if not items:
        return 0
    if sum_w <= W:
        return sum_v
    # Same-weight pruning: at most W // w items of weight w can be
    # taken, and an optimal set uses the most valuable ones.
    items.sort()
    kept = []
    ka = kept.append
    i = 0
    n = len(items)
    sum_w = 0
    sum_v = 0
    while i < n:
        j = i + 1
        w = items[i][0]
        while j < n and items[j][0] == w:
            j += 1
        k = W // w
        start = j - k if j - i > k else i
        for t in range(start, j):
            ka(items[t])
            sum_w += w
            sum_v += items[t][1]
        i = j
    if sum_w <= W:
        return sum_v
    # Same-value pruning: an optimal set uses the lightest items of
    # each value, and only as many as can fit together.
    by_val = [(v, w) for w, v in kept]
    by_val.sort()
    items = []
    ia = items.append
    i = 0
    n = len(by_val)
    sum_w = 0
    sum_v = 0
    while i < n:
        v = by_val[i][0]
        acc = 0
        while i < n and by_val[i][0] == v:
            w = by_val[i][1]
            if acc + w > W:
                break
            acc += w
            ia((w, v))
            sum_w += w
            sum_v += v
            i += 1
        while i < n and by_val[i][0] == v:
            i += 1
    if sum_w <= W:
        return sum_v
    n = len(items)
    d = W if W < sum_v else sum_v
    # Heaviest first keeps the frontier small while it grows.
    items.sort(reverse=True)
    # Frontier first, with a work budget near the packed DP's cost
    # (and near meet-in-the-middle's, when that is an option): the
    # frontier wins whenever it stays small, and the budget bounds
    # the wasted work when it does not.
    budget = n * d * 2 // 100
    if budget < 3000:
        budget = 3000
    if n <= 34:
        mb = (1 << (n // 2)) * 8 + 3000
        if mb < budget:
            budget = mb
    ans = frontier(items, W, budget)
    if ans is not None:
        return ans
    if n <= 34 and (1 << (n // 2)) * 80 < n * d:
        return mitm(items, W)
    if d <= 2000000:
        if W <= sum_v:
            return swar_cap(items, W)
        return swar_val(items, W, sum_v)
    return frontier(items, W, 1 << 62)


def main():
    names = []
    try:
        names = [f for f in os.listdir("/input") if f.endswith(".in")]
    except OSError:
        names = []
    if names:
        name = names[0]
        in_path = "/input/" + name
        out_path = "/output/" + name[:-3] + ".out"
        os.makedirs("/output", exist_ok=True)
    else:
        in_path = sys.argv[1]
        out_path = sys.argv[2]
    with open(in_path, "rb") as fh:
        nums = list(map(int, fh.read().split()))
    out = []
    oa = out.append
    if nums:
        i = 1
        for _ in range(nums[0]):
            N = nums[i]
            W = nums[i + 1]
            i += 2
            start = i
            i += N + N
            sum_w = 0
            sum_v = 0
            for j in range(start, i, 2):
                w = nums[j]
                v = nums[j + 1]
                if w <= W and v:
                    sum_w += w
                    sum_v += v
            if sum_w <= W:
                oa(sum_v)
                continue
            items = []
            ia = items.append
            for j in range(start, i, 2):
                w = nums[j]
                v = nums[j + 1]
                if w <= W and v:
                    ia((w, v))
            oa(solve(items, W, sum_w, sum_v))
    with open(out_path, "w") as fh:
        fh.write("\n".join(map(str, out)))
        if out:
            fh.write("\n")


if __name__ == "__main__":
    main()
