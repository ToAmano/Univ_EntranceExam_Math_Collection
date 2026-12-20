/** Convert Astro content entries into compact, public search records. */
export function buildSearchRecords(entries) {
	return entries
		.filter((entry) => entry.data.type === 'solution' && /^[1-9]\d*$/.test(entry.data.question))
		.map((entry) => ({
			university: entry.data.university,
			category: entry.data.category,
			year: Number(entry.data.year),
			question: Number(entry.data.question),
			tags: entry.data.tags ?? [],
			slug: entry.slug,
		}))
		.filter((entry) => Number.isInteger(entry.year));
}

const TEX_ALIAS_REGEXES = [
	[/\\(?:d|t)?frac\{([^{}]+)\}\{([^{}]+)\}/g, '$1/$2'],
	[/\\sqrt\{([^{}]+)\}/g, '√($1)'],
	[/\\(?:leqq|leq|le)(?![a-zA-Z])/g, '<='],
	[/\\(?:geqq|geq|ge)(?![a-zA-Z])/g, '>='],
	[/\\(?:neq|ne)(?![a-zA-Z])/g, '!='],
	[/\\int(?![a-zA-Z])/g, '∫'],
	[/\\sum(?![a-zA-Z])/g, '∑'],
	[/\\prod(?![a-zA-Z])/g, '∏'],
	[/\\sqrt(?![a-zA-Z])/g, '√'],
	[/\\infty(?![a-zA-Z])/g, '∞'],
	[/\\pi(?![a-zA-Z])/g, 'π'],
	[/\\theta(?![a-zA-Z])/g, 'θ'],
	[/\\alpha(?![a-zA-Z])/g, 'α'],
	[/\\beta(?![a-zA-Z])/g, 'β'],
	[/\\gamma(?![a-zA-Z])/g, 'γ'],
	[/\\delta(?![a-zA-Z])/g, 'δ'],
	[/\\lambda(?![a-zA-Z])/g, 'λ'],
	[/\\sigma(?![a-zA-Z])/g, 'σ'],
	[/\\omega(?![a-zA-Z])/g, 'ω'],
	[/\\(?:varphi|phi)(?![a-zA-Z])/g, 'φ'],
	[/\\(?:times)(?![a-zA-Z])/g, '×'],
	[/\\(?:cdot)(?![a-zA-Z])/g, '・'],
	[/\\(?:pm)(?![a-zA-Z])/g, '±'],
	[/\\(?:to|rightarrow)(?![a-zA-Z])/g, '→'],
	[/\\(?:Rightarrow)(?![a-zA-Z])/g, '⇒'],
	[/\\(?:Leftrightarrow|Longleftrightarrow)(?![a-zA-Z])/g, '⇔'],
	[/\\(?:overrightarrow|vec)(?![a-zA-Z])/g, 'vec '],
	[/\\(?:ln)(?![a-zA-Z])/g, 'log'],
];

/**
 * Normalize text and queries for math-friendly, case/width/TeX-tolerant keyword matching.
 * Replaces uppercase Greek summation/product symbols before lowercasing to avoid colliding with \sigma.
 */
export function normalizeSearchText(text) {
	if (!text) return '';
	let s = String(text)
		.normalize('NFKC')
		.replace(/[Σ∑]/g, '∑')
		.replace(/[Π∏]/g, '∏')
		.toLowerCase();

	for (const [re, repl] of TEX_ALIAS_REGEXES) {
		s = s.replace(re, repl);
	}

	s = s
		.replace(/[≦≤]/g, '<=')
		.replace(/[≧≥]/g, '>=')
		.replace(/≠/g, '!=')
		.replace(/\\([a-z]+)/g, ' $1 ')
		.replace(/[{}]/g, '')
		.replace(/\s*(<=|>=|!=|[=+\-*/^(),<>])\s*/g, '$1')
		.replace(/\s+/g, ' ')
		.trim();

	// Collapse Japanese katakana/kanji middle dots (e.g. コーシー・シュワルツ <-> コーシーシュワルツ).
	s = s.replace(/([\u3040-\u30ff\u4e00-\u9fffー])[・･](?=[\u3040-\u30ff\u4e00-\u9fffー])/g, '$1');
	return s;
}

/** Parse whitespace-separated search terms into normalized unique tokens. */
export function parseSearchQuery(query) {
	const normalized = normalizeSearchText(query);
	if (!normalized) return [];
	const seen = new Set();
	const terms = [];
	for (const part of normalized.split(' ')) {
		if (part && !seen.has(part)) {
			seen.add(part);
			terms.push(part);
		}
	}
	return terms;
}

/** Attach pre-normalized fields from search-index.json onto a search row object. */
export function prepareIndexedRow(row, indexEntry) {
	const groups = Array.isArray(indexEntry?.g) ? indexEntry.g : [];
	const problemText = typeof indexEntry?.p === 'string' ? indexEntry.p : '';
	const solutionText = typeof indexEntry?.s === 'string' ? indexEntry.s : '';
	const metaText = row.title || `${row.university} ${row.category} ${row.year}年 第${row.question}問`;

	row.groups = groups;
	row.problemText = problemText;
	row.solutionText = solutionText;
	row.normMeta = normalizeSearchText(`${metaText} ${(row.tags || []).join(' ')}`);
	row.normGroups = normalizeSearchText(groups.join(' '));
	row.normProblem = normalizeSearchText(problemText);
	row.normSolution = normalizeSearchText(solutionText);
	return row;
}

function countOccurrences(haystack, needle, maxCount = 4) {
	if (!haystack || !needle) return 0;
	let count = 0;
	let idx = 0;
	while (count < maxCount) {
		idx = haystack.indexOf(needle, idx);
		if (idx === -1) break;
		count++;
		idx += needle.length;
	}
	return count;
}

function ensureNormFields(record) {
	if (record.normMeta !== undefined) return record;
	const metaText = record.title || `${record.university} ${record.category} ${record.year}年 第${record.question}問`;
	return {
		...record,
		groups: record.groups || [],
		problemText: record.problemText || '',
		solutionText: record.solutionText || '',
		normMeta: normalizeSearchText(`${metaText} ${(record.tags || []).join(' ')}`),
		normGroups: normalizeSearchText((record.groups || []).join(' ')),
		normProblem: normalizeSearchText(record.problemText || ''),
		normSolution: normalizeSearchText(record.solutionText || ''),
	};
}

/** Score a record against normalized query terms; returns match details or null. */
export function scoreRecordMatch(record, terms, queryScope = 'all') {
	if (!terms || terms.length === 0) return { score: 0, field: null, text: '' };
	const r = ensureNormFields(record);
	const includeSolution = queryScope !== 'problem';

	let score = 0;
	let bestField = null;
	let bestPriority = -1;

	for (const term of terms) {
		const inMeta = r.normMeta.includes(term);
		const inGroup = r.normGroups.includes(term);
		const probHits = countOccurrences(r.normProblem, term);
		const solHits = includeSolution ? countOccurrences(r.normSolution, term) : 0;

		if (!inMeta && !inGroup && probHits === 0 && solHits === 0) {
			return null;
		}
		if (inMeta) score += 12;
		if (inGroup) score += 10;
		if (probHits > 0) score += 6 + Math.min(3, probHits - 1);
		if (solHits > 0) score += 3 + Math.min(3, solHits - 1);

		if (probHits > 0 && bestPriority < 3) {
			bestPriority = 3;
			bestField = 'problem';
		} else if (inGroup && bestPriority < 2) {
			bestPriority = 2;
			bestField = 'group';
		} else if (solHits > 0 && bestPriority < 1) {
			bestPriority = 1;
			bestField = 'solution';
		} else if (inMeta && bestPriority < 0) {
			bestPriority = 0;
			bestField = 'meta';
		}
	}

	if (terms.length >= 2) {
		const phrase = terms.join(' ');
		if (r.normGroups.includes(phrase) || r.normProblem.includes(phrase)) score += 5;
		else if (includeSolution && r.normSolution.includes(phrase)) score += 2;
	}

	const rawText =
		bestField === 'problem' ? r.problemText
		: bestField === 'group' ? (r.groups || []).join(' ／ ')
		: bestField === 'solution' ? r.solutionText
		: '';

	return { score, field: bestField, text: rawText };
}

function escapeRegExp(str) {
	return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function buildFlexibleTermRegex(term) {
	// Allow optional middle dots or whitespace around operators/characters for snippet highlighting.
	const chars = Array.from(term);
	if (!chars.length || chars.length > 48) return null;
	const parts = chars.map((ch) => {
		if (ch === '<') return '(?:<=|[≦≤<])';
		if (ch === '>') return '(?:>=|[≧≥>])';
		return escapeRegExp(ch);
	});
	try {
		return new RegExp(parts.join('[\\s・･]*'), 'i');
	} catch {
		return null;
	}
}

/**
 * Extract a short readable snippet with highlighted match segments for DOM-safe rendering.
 * Returns null if no snippet text is available.
 */
export function buildSnippetSegments(rawText, terms, maxLen = 110) {
	if (!rawText || !terms || terms.length === 0) return null;

	const rawLower = rawText.normalize('NFKC').toLowerCase();
	let hitStart = -1;
	let hitEnd = -1;

	for (const term of terms) {
		const directIdx = rawLower.indexOf(term);
		if (directIdx !== -1) {
			hitStart = directIdx;
			hitEnd = directIdx + term.length;
			break;
		}
		const flexRe = buildFlexibleTermRegex(term);
		if (flexRe) {
			const m = flexRe.exec(rawText.normalize('NFKC'));
			if (m) {
				hitStart = m.index;
				hitEnd = m.index + m[0].length;
				break;
			}
		}
	}

	const normSrc = rawText.normalize('NFKC');
	if (hitStart === -1) {
		const clipped = normSrc.length > maxLen ? `${normSrc.slice(0, maxLen)}…` : normSrc;
		return [{ text: clipped, highlight: false }];
	}

	const half = Math.floor((maxLen - (hitEnd - hitStart)) / 2);
	const winStart = Math.max(0, hitStart - Math.max(20, half));
	const winEnd = Math.min(normSrc.length, winStart + maxLen);
	const prefix = winStart > 0 ? '…' : '';
	const suffix = winEnd < normSrc.length ? '…' : '';

	const windowText = normSrc.slice(winStart, winEnd);
	const relStart = hitStart - winStart;
	const relEnd = Math.min(windowText.length, hitEnd - winStart);

	const segments = [];
	if (prefix) segments.push({ text: prefix, highlight: false });
	if (relStart > 0) segments.push({ text: windowText.slice(0, relStart), highlight: false });
	if (relEnd > relStart) segments.push({ text: windowText.slice(relStart, relEnd), highlight: true });
	if (relEnd < windowText.length) segments.push({ text: windowText.slice(relEnd), highlight: false });
	if (suffix) segments.push({ text: suffix, highlight: false });
	return segments;
}

/** Filter and sort records without changing the source array. */
export function filterSearchRecords(records, filters) {
	const tags = filters.tags ?? [];
	const terms = parseSearchQuery(filters.query || '');
	const queryScope = filters.queryScope === 'problem' ? 'problem' : 'all';

	const matched = [];
	for (const record of records) {
		if (
			(filters.university && record.university !== filters.university) ||
			(filters.category && record.category !== filters.category) ||
			(filters.yearFrom != null && record.year < filters.yearFrom) ||
			(filters.yearTo != null && record.year > filters.yearTo) ||
			(tags.length > 0 && !(filters.tagMode === 'any'
				? tags.some((tag) => record.tags.includes(tag))
				: tags.every((tag) => record.tags.includes(tag))))
		) {
			continue;
		}
		if (terms.length > 0) {
			const hit = scoreRecordMatch(record, terms, queryScope);
			if (!hit) continue;
			matched.push({
				...record,
				_matchScore: hit.score,
				_snippetField: hit.field,
				_snippetSegments: buildSnippetSegments(hit.text, terms),
			});
		} else {
			matched.push(record);
		}
	}

	const useRelevance = filters.sort === 'relevance' && terms.length > 0;
	const yearDirection = filters.sort === 'oldest' ? 1 : -1;

	return matched.sort((a, b) => {
		if (useRelevance && (b._matchScore ?? 0) !== (a._matchScore ?? 0)) {
			return (b._matchScore ?? 0) - (a._matchScore ?? 0);
		}
		return (
			yearDirection * (a.year - b.year) ||
			a.university.localeCompare(b.university) ||
			a.category.localeCompare(b.category) ||
			a.question - b.question
		);
	});
}
