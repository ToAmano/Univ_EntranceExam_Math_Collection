import assert from 'node:assert/strict';
import test from 'node:test';

import { extractExcerpt } from '../src/utils/excerpt.mjs';

test('extractExcerpt formats fractions, roots, and Greek/math symbols readably', () => {
  const md = `---
title: test
---
A，Bの2人がいる．投げたとき表裏の出る確率がそれぞれ $\\dfrac{1}{2}$ のコインが1枚あり，$0 \\leqq x \\leqq \\dfrac{\\pi}{4}$ と $\\sqrt{3}$ を考える．`;
  const out = extractExcerpt(md, 200);
  assert.ok(out.includes('1/2'), out);
  assert.ok(out.includes('0 ≦ x ≦ π/4'), out);
  assert.ok(out.includes('√3'), out);
  assert.equal(out.includes('{1}{2}'), false);
});

test('extractExcerpt strips align, pmatrix, figure blocks, and nested fractions cleanly', () => {
  const md = `関数 $f(x)$ に対し
$$
\\begin{align}
F(x) = \\int_0^1 \\dfrac{|t-x|}{t+1} dt
\\end{align}
$$
および行列 $A=\\begin{pmatrix} 2 & 1 \\\\ 0 & 2 \\end{pmatrix}$ を考える．
<figure id="fig_1"><img src="/x.svg" alt="図" /><figcaption>図1</figcaption></figure>
極限 $\\lim_{n\\to\\infty} \\dfrac{1}{\\sqrt{n+1}}$ を求めよ．`;
  const out = extractExcerpt(md, 250);
  assert.equal(out.includes('{align}'), false);
  assert.equal(out.includes('{pmatrix}'), false);
  assert.equal(out.includes('<figure'), false);
  assert.ok(out.includes('∫_0^1 (|t-x|)/(t+1) dt'), out);
  assert.ok(out.includes('1/√(n+1)'), out);
  assert.ok(out.includes('n→∞'), out);
});

test('extractExcerpt preserves escaped set braces while removing grouping braces', () => {
  const md = `数列 $\\{a_m\\}$ に対し $x^{2n} + \\dfrac{1}{n^a}$ とおく．`;
  const out = extractExcerpt(md, 200);
  assert.ok(out.includes('{a_m}'), out);
  assert.ok(out.includes('x^2n + 1/n^a'), out);
});
