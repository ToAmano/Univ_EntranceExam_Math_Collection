import assert from 'node:assert/strict';
import test from 'node:test';

import {
	buildSearchRecords,
	buildSnippetSegments,
	filterSearchRecords,
	normalizeSearchText,
	parseSearchQuery,
	prepareIndexedRow,
} from '../src/lib/compound-search.mjs';

const entries = [
	{ slug: 'utokyo-zenki-2024-1-solution', data: { type: 'solution', university: 'utokyo', category: 'zenki', year: '2024', question: '1', tags: ['数列', '極限'] } },
	{ slug: 'utokyo-kouki-2020-2-solution', data: { type: 'solution', university: 'utokyo', category: 'kouki', year: '2020', question: '2', tags: ['数列'] } },
	{ slug: 'ukyoto-zenki-2018-3-solution', data: { type: 'solution', university: 'ukyoto', category: 'zenki', year: '2018', question: '3', tags: ['極限'] } },
	{ slug: 'titech-zenki-2016-1-solution', data: { type: 'solution', university: 'titech', category: 'zenki', year: '2016', question: '1', tags: [] } },
	{ slug: 'utokyo-zenki-2024-1-problem', data: { type: 'problem', university: 'utokyo', category: 'zenki', year: '2024', question: '1', tags: ['数列'] } },
	{ slug: 'utokyo-zenki-2024-0-summary', data: { type: 'summary', university: 'utokyo', category: 'zenki', year: '2024', question: '0', tags: [] } },
];

test('search records contain one row per actual solution page', () => {
	const records = buildSearchRecords(entries);
	assert.equal(records.length, 4);
	assert.deepEqual(records[0], {
		university: 'utokyo', category: 'zenki', year: 2024, question: 1,
		tags: ['数列', '極限'], slug: 'utokyo-zenki-2024-1-solution',
	});
});

test('university, schedule and inclusive year range combine', () => {
	const records = buildSearchRecords(entries);
	const result = filterSearchRecords(records, {
		university: 'utokyo', category: 'zenki', yearFrom: 2024, yearTo: 2024,
		tags: [], tagMode: 'all', sort: 'newest',
	});
	assert.deepEqual(result.map((item) => item.slug), ['utokyo-zenki-2024-1-solution']);
});

test('multiple topic tags support both all and any matching', () => {
	const records = buildSearchRecords(entries);
	const filters = { university: '', category: '', yearFrom: null, yearTo: null, tags: ['数列', '極限'], tagMode: 'all', sort: 'newest' };
	assert.deepEqual(filterSearchRecords(records, filters).map((item) => item.slug), ['utokyo-zenki-2024-1-solution']);
	assert.deepEqual(filterSearchRecords(records, { ...filters, tagMode: 'any' }).map((item) => item.slug), [
		'utokyo-zenki-2024-1-solution', 'utokyo-kouki-2020-2-solution', 'ukyoto-zenki-2018-3-solution',
	]);
});

test('oldest sort and empty result are stable', () => {
	const records = buildSearchRecords(entries);
	const filters = { university: '', category: '', yearFrom: null, yearTo: null, tags: [], tagMode: 'all', sort: 'oldest' };
	assert.deepEqual(filterSearchRecords(records, filters).map((item) => item.year), [2016, 2018, 2020, 2024]);
	assert.deepEqual(filterSearchRecords(records, { ...filters, university: 'utokyo', tags: ['整数'] }), []);
});

test('normalizeSearchText handles TeX aliases, fullwidth chars, and Japanese middle dots', () => {
	assert.equal(normalizeSearchText('コーシー・シュワルツ'), 'コーシーシュワルツ');
	assert.equal(normalizeSearchText('コーシーシュワルツ'), 'コーシーシュワルツ');
	assert.equal(normalizeSearchText('\\sin x + \\dfrac{1}{2} \\leqq 1'), 'sin x+1/2<=1');
	assert.equal(normalizeSearchText('ｘ^2 + y^2 = 1'), 'x^2+y^2=1');
	assert.notEqual(normalizeSearchText('\\sum'), normalizeSearchText('\\sigma'));
});

test('keyword search combines AND terms across problem, solution, and problem group names', () => {
	const rows = buildSearchRecords(entries);
	prepareIndexedRow(rows[0], {
		g: ['線分・直線の通過領域'],
		p: '線分 PQ が通過する領域の面積を求めよ．',
		s: 'コーシー・シュワルツの不等式より sin θ + cos θ ≦ √(2)．',
	});
	prepareIndexedRow(rows[1], {
		g: ['チェビシェフ多項式'],
		p: '多項式 T_n(x) に関する命題を示せ．',
		s: '帰納法により証明する．',
	});
	prepareIndexedRow(rows[2], {
		p: '極限 ∫_0^1 x^n dx を求めよ．',
		s: '部分積分を繰り返す．',
	});
	prepareIndexedRow(rows[3], {
		p: '体積を求めよ．',
		s: '断面積は π/2 である．',
	});

	// Cross-field AND: group name + solution formula without middle dot
	const cauchy = filterSearchRecords(rows, {
		query: '通過領域 コーシーシュワルツ',
		queryScope: 'all',
		sort: 'relevance',
	});
	assert.deepEqual(cauchy.map((item) => item.slug), ['utokyo-zenki-2024-1-solution']);
	assert.equal(cauchy[0]._snippetField, 'group');

	// Scope 'problem' ignores matches that appear only in solutionText
	const probOnly = filterSearchRecords(rows, {
		query: 'コーシーシュワルツ',
		queryScope: 'problem',
		sort: 'relevance',
	});
	assert.deepEqual(probOnly, []);

	// TeX query matches Unicode symbol in cleaned index
	const texInt = filterSearchRecords(rows, {
		query: '\\int',
		queryScope: 'all',
		sort: 'relevance',
	});
	assert.deepEqual(texInt.map((item) => item.slug), ['ukyoto-zenki-2018-3-solution']);
});

test('relevance sort ranks problem/group matches above solution-only matches and builds highlights', () => {
	const rows = buildSearchRecords(entries).slice(0, 2);
	prepareIndexedRow(rows[0], {
		p: '方程式の解の個数を求めよ．',
		s: '増減表を書いて極値を調べる．',
	});
	prepareIndexedRow(rows[1], {
		g: ['増減表による実数解の個数'],
		p: '増減表を用いて実数解を求めよ．',
		s: '微分して増減表を作る．',
	});
	const res = filterSearchRecords(rows, { query: '増減表', queryScope: 'all', sort: 'relevance' });
	assert.deepEqual(res.map((r) => r.slug), ['utokyo-kouki-2020-2-solution', 'utokyo-zenki-2024-1-solution']);

	const segments = buildSnippetSegments('コーシー・シュワルツの不等式を用いる．', parseSearchQuery('コーシーシュワルツ'));
	assert.ok(segments && segments.some((s) => s.highlight && s.text.includes('コーシー・シュワルツ')));
});
