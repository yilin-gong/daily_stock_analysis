import removeMd from 'remove-markdown';

/**
 * Convert Markdown to plain text
 * Uses remove-markdown library for proper Markdown parsing
 */
export function markdownToPlainText(markdown: string, { preserveLinks = false } = {}): string {
  if (!markdown) return '';

  const links: string[] = [];
  const source = preserveLinks
    ? markdown.replace(
      /(?<![!\\])\[((?:\\.|[^\]\\\n])+)\]\((?:<(https?:\/\/[^\s<>]+)>|(https?:\/\/(?:[^\s()]|\([^\s()]*\))+))\)/g,
      (_match, label: string, angleUrl: string | undefined, plainUrl: string | undefined) => {
        const url = angleUrl ?? plainUrl;
        if (!url) return label;
        const index = links.push(url) - 1;
        return `${label.replace(/\\([[\]])/g, '$1')} — \uE000${index}\uE001`;
      },
    )
    : markdown;

  const plainText = removeMd(source, {
    gfm: true,
    useImgAltText: true,
    stripListLeaders: true,
  });

  // Additional post-processing to remove GFM table separator lines (e.g. |---|)
  // that remove-markdown sometimes leaves behind.
  return plainText
    .replace(/\n\|?[\s|:-]+\|?\s*(?=\n|$)/g, '\n')
    .replace(/\uE000(\d+)\uE001/g, (marker, index: string) => links[Number(index)] ?? marker)
    .trim();
}
