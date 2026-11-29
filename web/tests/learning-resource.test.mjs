import assert from 'node:assert/strict';
import test from 'node:test';

import { buildLearningResourceJsonLd, hasSolutionContent } from '../src/utils/learning-resource.mjs';

const url = 'https://example.test/solutions/utokyo-zenki-2020-1-solution/';

test('LearningResource lists the problem, solution, and visible topic tags', () => {
  const resource = buildLearningResourceJsonLd({
    url,
    name: '東京大学 前期 2020年 数学 第1問',
    description: '問題文と解答解説',
    identifier: 'utokyo/zenki/2020/1',
    tags: ['数列', '極限'],
    hasProblem: true,
    hasSolution: true,
  });

  assert.equal(resource['@type'], 'LearningResource');
  assert.equal(resource.url, url);
  assert.equal(resource.identifier, 'utokyo/zenki/2020/1');
  assert.deepEqual(resource.keywords, ['数列', '極限']);
  assert.deepEqual(resource.hasPart, [
    { '@type': 'CreativeWork', name: '問題文', url: `${url}#problem` },
    { '@type': 'CreativeWork', name: '解答解説', url: `${url}#solution` },
  ]);
});

test('LearningResource omits absent sections and tags', () => {
  const resource = buildLearningResourceJsonLd({
    url,
    name: '東京大学 前期 2020年 数学 第1問',
    description: '問題文',
    identifier: 'utokyo/zenki/2020/1',
    hasProblem: true,
    hasSolution: false,
  });

  assert.deepEqual(resource.hasPart, [
    { '@type': 'CreativeWork', name: '問題文', url: `${url}#problem` },
  ]);
  assert.equal('keywords' in resource, false);
});

test('editorial notes and missing-answer placeholders are not solutions', () => {
  assert.equal(hasSolutionContent(''), false);
  assert.equal(hasSolutionContent('（手書き解答なし）'), false);
  assert.equal(hasSolutionContent('<div class="editorial-note">【自動文字起こし・要確認】</div>'), false);
  assert.equal(hasSolutionContent('## 【解答】\n\n$\\cdots$(答)\n\n## 【解説】'), false);
  assert.equal(hasSolutionContent('## 【解答】\n\n$x=1$．'), true);
});
