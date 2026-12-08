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

/** Filter and sort records without changing the source array. */
export function filterSearchRecords(records, filters) {
	const tags = filters.tags ?? [];
	const matches = records.filter((record) =>
		(!filters.university || record.university === filters.university) &&
		(!filters.category || record.category === filters.category) &&
		(filters.yearFrom == null || record.year >= filters.yearFrom) &&
		(filters.yearTo == null || record.year <= filters.yearTo) &&
		(tags.length === 0 || (filters.tagMode === 'any'
			? tags.some((tag) => record.tags.includes(tag))
			: tags.every((tag) => record.tags.includes(tag))))
	);
	const yearDirection = filters.sort === 'oldest' ? 1 : -1;
	return matches.sort((a, b) =>
		yearDirection * (a.year - b.year) ||
		a.university.localeCompare(b.university) ||
		a.category.localeCompare(b.category) ||
		a.question - b.question
	);
}
