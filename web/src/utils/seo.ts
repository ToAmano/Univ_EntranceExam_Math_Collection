export interface BreadcrumbItemInput {
	name: string;
	url: string;
}

// パンくずリストの構造化データ。検索結果にパンくず(URL代わりの階層パス)を
// 表示させるための標準的な形式。最後の要素(現在ページ)はリンクが無い場合も
// あるが、BreadcrumbListのitem自体は常にURLを要求するため、呼び出し側で
// 現在ページのURLを渡す想定(リンクとして機能しなくてもitemとしては有効)。
export function buildBreadcrumbListJsonLd(items: BreadcrumbItemInput[]) {
	return {
		'@context': 'https://schema.org',
		'@type': 'BreadcrumbList',
		itemListElement: items.map((item, i) => ({
			'@type': 'ListItem',
			position: i + 1,
			name: item.name,
			item: item.url,
		})),
	};
}

export interface LearningResourceInput {
	url: string;
	name: string;
	description: string;
	identifier: string;
	tags?: string[];
	hasProblem: boolean;
	hasSolution: boolean;
}

export function hasSolutionContent(body: string | undefined): boolean {
	if (!body) return false;
	const content = body
		.replace(/<div class="editorial-note">[\s\S]*?<\/div>/g, '')
		.replace(/^#{1,6}\s*(?:【解答】|【解説】|\(\d+\))\s*$/gm, '')
		.replace(/\$\\cdots\$\s*\(答\)/g, '')
		.replace(/（手書き解答なし）/g, '')
		.trim();
	return content.length > 0;
}

export function buildLearningResourceJsonLd(input: LearningResourceInput): Record<string, unknown> {
	const hasPart: Record<string, string>[] = [];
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
