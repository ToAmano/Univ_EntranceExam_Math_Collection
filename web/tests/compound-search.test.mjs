import assert from 'node:assert/strict';
import test from 'node:test';

import { buildSearchRecords, filterSearchRecords } from '../src/lib/compound-search.mjs';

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
