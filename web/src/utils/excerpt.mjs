const GREEK_AND_SYMBOLS = new Map([
  ['alpha', 'α'], ['beta', 'β'], ['gamma', 'γ'], ['delta', 'δ'],
  ['epsilon', 'ε'], ['varepsilon', 'ε'], ['zeta', 'ζ'], ['eta', 'η'],
  ['theta', 'θ'], ['vartheta', 'θ'], ['iota', 'ι'], ['kappa', 'κ'],
  ['lambda', 'λ'], ['mu', 'μ'], ['nu', 'ν'], ['xi', 'ξ'],
  ['pi', 'π'], ['varpi', 'π'], ['rho', 'ρ'], ['varrho', 'ρ'],
  ['sigma', 'σ'], ['varsigma', 'σ'], ['tau', 'τ'], ['upsilon', 'υ'],
  ['phi', 'φ'], ['varphi', 'φ'], ['chi', 'χ'], ['psi', 'ψ'], ['omega', 'ω'],
  ['Gamma', 'Γ'], ['Delta', 'Δ'], ['Theta', 'Θ'], ['Lambda', 'Λ'],
  ['Xi', 'Ξ'], ['Pi', 'Π'], ['Sigma', 'Σ'], ['Phi', 'Φ'], ['Psi', 'Ψ'], ['Omega', 'Ω'],
  ['le', '≦'], ['leq', '≦'], ['leqq', '≦'],
  ['ge', '≧'], ['geq', '≧'], ['geqq', '≧'],
  ['neq', '≠'], ['ne', '≠'], ['equiv', '≡'], ['approx', '≈'], ['sim', '∼'],
  ['pm', '±'], ['mp', '∓'], ['times', '×'], ['div', '÷'], ['cdot', '·'],
  ['cdots', '…'], ['dots', '…'], ['ldots', '…'], ['vdots', '⋮'], ['ddots', '⋱'],
  ['infty', '∞'], ['partial', '∂'], ['nabla', '∇'],
  ['to', '→'], ['rightarrow', '→'], ['longrightarrow', '→'],
  ['leftarrow', '←'], ['gets', '←'], ['mapsto', '↦'],
  ['Rightarrow', '⇒'], ['implies', '⇒'], ['Leftarrow', '⇐'],
  ['iff', '⇔'], ['Leftrightarrow', '⇔'],
  ['in', '∈'], ['notin', '∉'], ['ni', '∋'],
  ['subset', '⊂'], ['subseteq', '⊆'], ['supset', '⊃'], ['supseteq', '⊇'],
  ['cup', '∪'], ['cap', '∩'], ['emptyset', '∅'], ['varnothing', '∅'],
  ['forall', '∀'], ['exists', '∃'], ['because', '∵'], ['therefore', '∴'],
  ['int', '∫'], ['iint', '∬'], ['sum', 'Σ'], ['prod', 'Π'],
  ['angle', '∠'], ['triangle', '△'], ['perp', '⊥'], ['parallel', '∥'],
  ['circ', '∘'], ['degree', '°'], ['ell', 'ℓ'], ['prime', '′'],
]);

const NAMED_FUNCTIONS = new Set([
  'sin', 'cos', 'tan', 'cot', 'sec', 'csc',
  'arcsin', 'arccos', 'arctan', 'sinh', 'cosh', 'tanh',
  'log', 'ln', 'exp', 'lim', 'max', 'min', 'sup', 'inf',
  'det', 'arg', 'deg', 'gcd', 'mod', 'pmod', 'bmod', 'dim', 'ker',
]);

const DROP_ARG_COMMANDS = new Set([
  'label', 'tag', 'ref', 'eqref', 'cref', 'Cref',
  'hspace', 'vspace', 'rule', 'phantom', 'hphantom', 'vphantom',
]);

const DROP_COMMANDS = new Set([
  'left', 'right', 'big', 'Big', 'bigg', 'Bigg',
  'bigl', 'bigr', 'Bigl', 'Bigr', 'biggl', 'biggr',
  'displaystyle', 'textstyle', 'scriptstyle',
  'limits', 'nolimits', 'quad', 'qquad', 'noindent', 'nonumber', 'notag',
]);

function readBalancedGroup(text, start, openChar = '{', closeChar = '}') {
  if (text[start] !== openChar) return null;
  let depth = 0;
  for (let i = start; i < text.length; i++) {
    if (text[i] === '\\' && i + 1 < text.length) {
      i++;
      continue;
    }
    if (text[i] === openChar) depth++;
    else if (text[i] === closeChar) {
      depth--;
      if (depth === 0) {
        return [text.slice(start + 1, i), i + 1];
      }
    }
  }
  return null;
}

function skipSpaces(text, index) {
  while (index < text.length && /\s/.test(text[index])) index++;
  return index;
}

function wrapIfCompound(expr) {
  const s = expr.trim();
  if (!s) return s;
  if (/^(?:[0-9]+√|√)?(?:[A-Za-z0-9α-ωΑ-Ωπθφ]+(?:\^[A-Za-z0-9]+|_[A-Za-z0-9]+)?|\([^()]+\))$/.test(s)) return s;
  if (s.startsWith('(') && s.endsWith(')')) {
    // Check if outer parens wrap the whole expression
    let depth = 0;
    let wrapsAll = true;
    for (let i = 0; i < s.length; i++) {
      if (s[i] === '(') depth++;
      else if (s[i] === ')') depth--;
      if (depth === 0 && i < s.length - 1) {
        wrapsAll = false;
        break;
      }
    }
    if (wrapsAll) return s;
  }
  return `(${s})`;
}

function replaceTexMacros(text) {
  let out = '';
  let i = 0;
  while (i < text.length) {
    if (text[i] !== '\\') {
      out += text[i++];
      continue;
    }

    // Escaped literal braces/symbols
    if (i + 1 < text.length && !/[A-Za-z]/.test(text[i + 1])) {
      const ch = text[i + 1];
      if (ch === '\\') {
        out += ' ';
      } else if (ch === '{') {
        out += '\uE000';
      } else if (ch === '}') {
        out += '\uE001';
      } else if (ch === ',' || ch === ';' || ch === ':' || ch === '!') {
        out += ch === '!' ? '' : ' ';
      } else if (ch === '|' || ch === '$' || ch === '%' || ch === '&' || ch === '#') {
        out += ch;
      } else {
        out += ' ';
      }
      i += 2;
      continue;
    }

    const match = /^\\([A-Za-z]+)/.exec(text.slice(i));
    if (!match) {
      i++;
      continue;
    }
    const cmd = match[1];
    let next = i + match[0].length;

    if (cmd === 'begin' || cmd === 'end') {
      const idx = skipSpaces(text, next);
      const envGroup = readBalancedGroup(text, idx);
      if (envGroup) {
        next = envGroup[1];
        const envName = envGroup[0].trim();
        if (cmd === 'begin' && (envName === 'tabular' || envName === 'array' || envName === 'numcases' || envName === 'subnumcases')) {
          const argIdx = skipSpaces(text, next);
          const opt = readBalancedGroup(text, argIdx);
          if (opt) next = opt[1];
        }
      }
      out += ' ';
      i = next;
      continue;
    }

    if (DROP_ARG_COMMANDS.has(cmd)) {
      const idx = skipSpaces(text, next);
      const grp = readBalancedGroup(text, idx);
      if (grp) next = grp[1];
      out += ' ';
      i = next;
      continue;
    }

    if (cmd === 'frac' || cmd === 'dfrac' || cmd === 'tfrac' || cmd === 'cfrac') {
      const idx1 = skipSpaces(text, next);
      const g1 = readBalancedGroup(text, idx1);
      if (g1) {
        const idx2 = skipSpaces(text, g1[1]);
        const g2 = readBalancedGroup(text, idx2);
        if (g2) {
          const num = replaceTexMacros(g1[0]).replace(/[{}]/g, '').trim();
          const den = replaceTexMacros(g2[0]).replace(/[{}]/g, '').trim();
          out += `${wrapIfCompound(num)}/${wrapIfCompound(den)}`;
          i = g2[1];
          continue;
        }
      }
    }

    if (cmd === 'sqrt') {
      let idx = skipSpaces(text, next);
      let rootDeg = '';
      if (text[idx] === '[') {
        const degGroup = readBalancedGroup(text, idx, '[', ']');
        if (degGroup) {
          rootDeg = degGroup[0].trim();
          idx = skipSpaces(text, degGroup[1]);
        }
      }
      const g = readBalancedGroup(text, idx);
      if (g) {
        const inner = replaceTexMacros(g[0]).replace(/[{}]/g, '').trim();
        const prefix = rootDeg ? `${rootDeg}√` : '√';
        out += `${prefix}${wrapIfCompound(inner)}`;
        i = g[1];
        continue;
      }
    }

    if (DROP_COMMANDS.has(cmd)) {
      out += ' ';
      i = next;
      continue;
    }

    if (GREEK_AND_SYMBOLS.has(cmd)) {
      out += GREEK_AND_SYMBOLS.get(cmd);
      i = next;
      continue;
    }

    if (NAMED_FUNCTIONS.has(cmd)) {
      const nextChar = text[next];
      out += (nextChar === '_' || nextChar === '^') ? ` ${cmd}` : ` ${cmd} `;
      i = next;
      continue;
    }

    // For formatting/accent wrappers like \text{...}, \mathrm{...}, \mathbb{R}, \vec{a}, etc.,
    // drop only the command name so its braced contents flow cleanly.
    const spaced = (
      cmd === 'text' || cmd === 'mathrm' || cmd === 'mathbf' || cmd === 'textbf'
      || cmd === 'mathbb' || cmd === 'mathcal' || cmd === 'boldsymbol' || cmd === 'bm'
      || cmd === 'overline' || cmd === 'bar' || cmd === 'vec' || cmd === 'overrightarrow'
      || cmd === 'hat' || cmd === 'tilde'
    );
    if (!spaced) {
      out += ' ';
    }
    i = next;
  }
  return out;
}

/**
 * Extract a plain-text excerpt from converted problem Markdown for meta descriptions.
 */
export function extractExcerpt(text, maxLength = 110) {
  if (!text) return '';

  let cleaned = text
    .replace(/^---[\s\S]*?---/, '')
    .replace(/<figure\b[\s\S]*?<\/figure>/gi, ' ')
    .replace(/<table\b[\s\S]*?<\/table>/gi, ' ')
    .replace(/!\[.*?\]\(.*?\)/g, ' ')
    .replace(/\[(.*?)\]\(.*?\)/g, '$1')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&nbsp;/g, ' ')
    .replace(/\\class\{[^}]*\}\{[\s\S]*?\}\}/g, ' ')
    .replace(/[#*`~]/g, '')
    .replace(/(?<!\\)\$+/g, '')
    .replace(/\\\[|\\\]|\\\(|\\\)/g, ' ');

  cleaned = replaceTexMacros(cleaned);

  cleaned = cleaned
    .replace(/&/g, ' ')
    .replace(/[{}]/g, '')
    .replace(/\uE000/g, '{')
    .replace(/\uE001/g, '}')
    .replace(/\s+/g, ' ')
    .trim();

  if (cleaned.length <= maxLength) return cleaned;
  return `${cleaned.slice(0, maxLength)}…`;
}
