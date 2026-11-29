/**
 * @typedef {{
 *   url: string,
 *   name: string,
 *   description: string,
 *   identifier: string,
 *   tags?: string[],
 *   hasProblem: boolean,
 *   hasSolution: boolean,
 * }} LearningResourceInput
 */

/** @param {string | undefined} body */
export function hasSolutionContent(body) {
	if (!body) return false;
	const content = body
		.replace(/<div class="editorial-note">[\s\S]*?<\/div>/g, '')
		.replace(/^#{1,6}\s*(?:【解答】|【解説】|\(\d+\))\s*$/gm, '')
		.replace(/\$\\cdots\$\s*\(答\)/g, '')
		.replace(/（手書き解答なし）/g, '')
		.trim();
	return content.length > 0;
}

/** @param {LearningResourceInput} input */
export function buildLearningResourceJsonLd(input) {
	const hasPart = [];
	if (input.hasProblem) {
		hasPart.push({ '@type': 'CreativeWork', name: '問題文', url: `${input.url}#problem` });
	}
	if (input.hasSolution) {
		hasPart.push({ '@type': 'CreativeWork', name: '解答解説', url: `${input.url}#solution` });
	}

	return {
		'@context': 'https://schema.org',
		'@type': 'LearningResource',
		'@id': `${input.url}#learning-resource`,
		name: input.name,
		url: input.url,
		description: input.description,
		identifier: input.identifier,
		inLanguage: 'ja',
		learningResourceType: '大学入試数学の過去問',
		...(input.tags?.length ? { keywords: input.tags } : {}),
		...(hasPart.length ? { hasPart } : {}),
	};
}
