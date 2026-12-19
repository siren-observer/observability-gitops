{
  // siren_verify（observability-gitops analysis/siren_verify）在浏览器里的移植：只做到 L2，方向和干预不在页面里做。
  const rngOf = seed => () => { seed |= 0; seed = seed + 0x6D2B79F5 | 0; let t = Math.imul(seed ^ seed >>> 15, 1 | seed); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; };
  const mean = a => a.reduce((s, x) => s + x, 0) / (a.length || 1);
  const sd = a => { const m = mean(a); return Math.sqrt(a.reduce((s, x) => s + (x - m) ** 2, 0) / Math.max(1, a.length - 1)); };
  const diff = a => a.slice(1).map((x, i) => x - a[i]);
  const pearson = (a, b) => {
    const n = a.length; if (n < 3) return 0;
    const ma = mean(a), mb = mean(b); let sab = 0, saa = 0, sbb = 0;
    for (let i = 0; i < n; i++) { const x = a[i] - ma, y = b[i] - mb; sab += x * y; saa += x * x; sbb += y * y; }
    return saa && sbb ? sab / Math.sqrt(saa * sbb) : 0;
  };
  const lagged = (x, y, l) => l > 0 ? [x.slice(0, -l), y.slice(l)] : l < 0 ? [x.slice(-l), y.slice(0, l)] : [x, y];
  const xcorrMax = (x, y, L) => { let br = 0, bl = 0; for (let l = -L; l <= L; l++) { const [a, b] = lagged(x, y, l); const r = pearson(a, b); if (Math.abs(r) > Math.abs(br)) { br = r; bl = l; } } return [br, bl]; };
  const shift = (y, rnd) => { const n = y.length, m = Math.max(1, Math.floor(n / 10)); const k = n > 2 * m ? m + Math.floor(rnd() * (n - 2 * m + 1)) : 1 + Math.floor(rnd() * (n - 1)); return y.slice(n - k).concat(y.slice(0, n - k)); };
  const gumbelTail = (obs, nul, B) => {
    const s = sd(nul), beta = s * Math.sqrt(6) / Math.PI + 1e-12, mu = mean(nul) - 0.5772 * beta;
    const pt = 1 - Math.exp(-Math.exp(-(obs - mu) / beta));
    const pe = (1 + nul.filter(v => v >= obs).length) / (1 + B);
    return pe > 10 / (B + 1) ? pe : Math.min(pt, pe);
  };
  // 零分布 = 环移替代下"扫完所有滞后的最大 |r|"，尾部 Gumbel 外推
  const scan = (x, y, L, B, rnd) => {
    const [r, l] = xcorrMax(x, y, L);
    const nul = []; for (let b = 0; b < B; b++) nul.push(Math.abs(xcorrMax(x, shift(y, rnd), L)[0]));
    return [r, l, gumbelTail(Math.abs(r), nul, B)];
  };
  const acf = (x, L) => { const m = mean(x), n = x.length; let c0 = 0; for (const v of x) c0 += (v - m) ** 2; const out = [1]; for (let k = 1; k <= L; k++) { let c = 0; for (let i = 0; i + k < n; i++) c += (x[i] - m) * (x[i + k] - m); out.push(c0 ? c / c0 : 0); } return out; };
  const neff = (x, y) => { const n = x.length, L = Math.max(1, Math.floor(n / 4)), ax = acf(x, L), ay = acf(y, L); let s = 1; for (let k = 1; k <= L; k++) s += 2 * (1 - k / n) * ax[k] * ay[k]; return Math.min(n, Math.max(3, n / Math.max(s, 1e-9))); };
  const solve = (A, b) => { const n = b.length, M = A.map((r, i) => r.concat([b[i]])); for (let c = 0; c < n; c++) { let p = c; for (let r = c + 1; r < n; r++) if (Math.abs(M[r][c]) > Math.abs(M[p][c])) p = r; [M[c], M[p]] = [M[p], M[c]]; if (Math.abs(M[c][c]) < 1e-12) continue; for (let r = 0; r < n; r++) if (r !== c) { const f = M[r][c] / M[c][c]; for (let k = c; k <= n; k++) M[r][k] -= f * M[c][k]; } } return M.map((r, i) => Math.abs(r[i]) < 1e-12 ? 0 : r[n] / r[i]); };
  const resid = (v, cols) => { const k = cols.length, AtA = cols.map(a => cols.map(b => a.reduce((s, x, i) => s + x * b[i], 0))), Atb = cols.map(a => a.reduce((s, x, i) => s + x * v[i], 0)); const w = solve(AtA, Atb); return v.map((x, i) => x - cols.reduce((s, c, j) => s + w[j] * c[i], 0)); };
  // 先差分再去季节；周期够 4 个用相位中位数，否则 2 阶傅里叶 + 趋势回归
  const deseason = (v, P) => {
    const n = v.length; if (!P || P < 2 || n < 2 * P) return v;
    if (n >= 4 * P) { const prof = []; for (let k = 0; k < P; k++) { const a = v.filter((_, i) => i % P === k).sort((p, q) => p - q); prof.push(a[a.length >> 1]); } return v.map((x, i) => x - prof[i % P]); }
    const t = v.map((_, i) => i), cols = [t.map(() => 1), t.map(i => i / n)];
    for (let k = 1; k <= 2; k++) { cols.push(t.map(i => Math.sin(2 * Math.PI * k * i / P))); cols.push(t.map(i => Math.cos(2 * Math.PI * k * i / P))); }
    return resid(v, cols);
  };
  const winsor = (v, q) => { const s = v.slice().sort((a, b) => a - b), lo = s[Math.floor(q * (s.length - 1))], hi = s[Math.ceil((1 - q) * (s.length - 1))]; return v.map(x => Math.min(hi, Math.max(lo, x))); };
  const bh = ps => { const m = ps.length, o = ps.map((p, i) => [p, i]).sort((a, b) => a[0] - b[0]), q = new Array(m); let run = 1; for (let j = m - 1; j >= 0; j--) { run = Math.min(run, o[j][0] * m / (j + 1)); q[o[j][1]] = Math.min(1, run); } return q; };
  const zs = a => { const m = mean(a), s = sd(a) || 1; return a.map(x => (x - m) / s); };
  // 面板第一主成分（幂迭代），作为共模对照
  const pc1 = D => { const k = D.length, n = D[0].length, Z = D.map(zs); const C = Z.map(a => Z.map(b => a.reduce((s, x, i) => s + x * b[i], 0))); let w = new Array(k).fill(1 / Math.sqrt(k)); for (let it = 0; it < 60; it++) { const u = C.map(r => r.reduce((s, x, j) => s + x * w[j], 0)); const nn = Math.hypot(...u) || 1; w = u.map(x => x / nn); } return Array.from({length: n}, (_, i) => Z.reduce((s, z, j) => s + z[i] * w[j], 0)); };

  const CP_LEVEL = ['L0 未确认的波动', 'L1 显著跳变', 'L2 持续且可复现的跳变', 'L2 持续且可复现的跳变', 'L4 已对上变更'];
  const LEVEL = ['L0 巧合候选', 'L1 稳健关联', 'L2 可复现关联', 'L3 有方向的预测关系', 'L4 干预验证'];
  const BLOCK = {
    low_n_eff: '有效样本量太小（强自相关/趋势），任何相关都不可信',
    not_significant: '与自相关匹配的替代检验 + 多重检验校正后不显著',
    spike_driven: '只由少数几个尖峰撑起，截尾后消失',
    shared_daily_cycle: '只是两边都有同一个日周期，去掉周期后不相关',
    not_replicated: '前后两半时间段没有各自复现（符号或滞后不一致）',
    common_mode: '控制集群共同因素（第一主成分）后消失：更像共同驱动',
    collection_artifact: '与采集变化同时发生：更像测量假象',
    no_direction: '最强相关在同一采样点，或页面不做条件 Granger：无法判定谁先',
    no_intervention_evidence: '还没对上同一时刻的变更或发布事件（下一步：查那个时间点的合并与发布记录）',
    transient: '只是短暂偏离，没有持续到最近的时间段'
  };
  const PRI = ['low_n_eff', 'shared_daily_cycle', 'spike_driven', 'not_significant', 'transient', 'collection_artifact', 'common_mode', 'not_replicated', 'no_direction', 'no_intervention_evidence'];
  const GATE = [[1, ['low_n_eff', 'not_significant', 'spike_driven', 'shared_daily_cycle', 'transient']], [2, ['not_replicated', 'common_mode', 'collection_artifact']], [3, ['no_direction']], [4, ['no_intervention_evidence']]];
  const grade = (blocked, labels = LEVEL) => { blocked.sort((a, b) => PRI.indexOf(a) - PRI.indexOf(b)); let level = 0, first = null; for (const [lv, stops] of GATE) { const hit = blocked.filter(b => stops.includes(b)); if (hit.length) { first = hit[0]; break; } level = lv; } return {level, label: labels[level], blocked_by: first, blocked_reason: first ? BLOCK[first] : null}; };

  // verify_batch：两两检验、统一 BH，再逐对补齐截尾、半段复现、共模对照
  const verifyBatch = (X, names, {maxLag = 3, period = null, B = 99, seed = 7, alpha = 0.05} = {}) => {
    const k = X.length, D = X.map(x => deseason(diff(x), period)), Draw = X.map(diff);
    const rnd = rngOf(seed), pairs = [];
    for (let i = 0; i < k; i++) for (let j = i + 1; j < k; j++) pairs.push([i, j]);
    const main = pairs.map(([i, j]) => scan(D[i], D[j], maxLag, B, rnd));
    const qs = bh(main.map(m => m[2]));
    const F = k >= 5 ? pc1(D) : null;
    return pairs.map(([i, j], idx) => {
      const [r, lag, p] = main[idx], q = qs[idx], dx = D[i], dy = D[j], blocked = [];
      const ne = neff(dx, dy); if (ne < 30) blocked.push('low_n_eff');
      const sig = q < alpha; if (!sig) blocked.push('not_significant');
      if (period) { const pr = scan(Draw[i], Draw[j], maxLag, B, rnd)[2]; if (pr < alpha && !sig) blocked.push('shared_daily_cycle'); }
      const w = scan(winsor(dx, 0.01), winsor(dy, 0.01), maxLag, B, rnd);
      if (sig && (w[2] >= alpha || Math.sign(w[0]) !== Math.sign(r))) blocked.push('spike_driven');
      const h = dx.length >> 1, a = scan(dx.slice(0, h), dy.slice(0, h), maxLag, B, rnd), b = scan(dx.slice(h), dy.slice(h), maxLag, B, rnd);
      const rep = a[2] < alpha && b[2] < alpha && Math.sign(a[0]) === Math.sign(b[0]) && Math.abs(a[1] - b[1]) <= 1;
      if (sig && !rep) blocked.push('not_replicated');
      let rc = null;
      if (F) { const one = F.map(() => 1); const c = scan(resid(dx, [one, F]), resid(dy, [one, F]), maxLag, B, rnd); rc = c[0]; if (sig && (c[2] >= alpha || Math.abs(c[0]) < 0.5 * Math.abs(r) || Math.sign(c[0]) !== Math.sign(r))) blocked.push('common_mode'); }
      blocked.push('no_direction', 'no_intervention_evidence');
      return Object.assign({a: names[i], b: names[j], r: +r.toFixed(3), lag, p: +p.toPrecision(3), q: +q.toPrecision(3), n: dx.length, n_eff: +ne.toFixed(1), r_controlled: rc == null ? null : +rc.toFixed(3), half1: +a[0].toFixed(3), half2: +b[0].toFixed(3)}, grade(blocked));
    });
  };

  // 变点：最大标准化均值差；零分布 = 去掉跳变后残差的平稳块自助（保留自相关），Gumbel 尾，BH
  const cpStat = x => { const n = x.length, m = Math.max(4, Math.floor(n / 12)); const dd = diff(x).map(Math.abs).sort((a, b) => a - b); const s = (dd[dd.length >> 1] || 0) / 0.954 / Math.SQRT2 + 1e-9; let best = [0, -1]; const cs = [0]; for (const v of x) cs.push(cs[cs.length - 1] + v); for (let k = m; k <= n - m; k++) { const d = (cs[n] - cs[k]) / (n - k) - cs[k] / k; const T = Math.abs(d) / s * Math.sqrt(k * (n - k) / n); if (T > best[0]) best = [T, k]; } return best; };
  const blockBoot = (e, rnd) => { const n = e.length, L = Math.max(2, Math.round(2 * Math.cbrt(n))), out = []; while (out.length < n) { let s = Math.floor(rnd() * n); let l = 1; while (rnd() > 1 / L && l < n) l++; for (let i = 0; i < l && out.length < n; i++) out.push(e[(s + i) % n]); } return out; };
  const changeBatch = (series, {B = 199, seed = 11, alpha = 0.05} = {}) => {
    const rnd = rngOf(seed);
    const res = series.map(({name, t, x, artifact}) => {
      const [T, k] = cpStat(x); if (k < 0) return null;
      const pre = x.slice(0, k), post = x.slice(k), before = mean(pre), after = mean(post);
      const e = x.map((v, i) => v - (i < k ? before : after)), nul = [];
      for (let b = 0; b < B; b++) nul.push(cpStat(blockBoot(e, rnd))[0]);
      const p = gumbelTail(T, nul, B);
      const tail = post.slice(Math.floor(post.length * 2 / 3)), half = post.length >> 1;
      return {name, at: t[k], k, n: x.length, before: +before.toFixed(3), after: +after.toFixed(3), change: +(after - before).toFixed(3), T: +T.toFixed(2), p: +p.toPrecision(3),
        persistent: Math.sign(mean(tail) - before) === Math.sign(after - before) && Math.abs(mean(tail) - before) >= 0.5 * Math.abs(after - before),
        replicated: [post.slice(0, half), post.slice(half)].every(h => Math.sign(mean(h) - before) === Math.sign(after - before) && Math.abs(mean(h) - before) >= 0.5 * Math.abs(after - before)),
        artifact: artifact ? artifact(t[k], Math.sign(after - before)) : false};
    }).filter(Boolean);
    const qs = bh(res.map(r => r.p));
    return res.map((r, i) => { const blocked = []; r.q = +qs[i].toPrecision(3); if (r.q >= alpha) blocked.push('not_significant'); if (!r.persistent) blocked.push('transient'); if (!r.replicated) blocked.push('not_replicated'); if (r.artifact) blocked.push('collection_artifact'); blocked.push('no_intervention_evidence'); const g = grade(blocked, CP_LEVEL); if (g.level === 3) g.level = 2; return Object.assign(r, g); });
  };

  window.sirenVerify = {verifyBatch, changeBatch, cpStat, BLOCK, LEVEL};
}
