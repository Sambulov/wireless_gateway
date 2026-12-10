#!/usr/bin/env node
// Mermaid → Unicode-рисунок (по умолчанию) или SVG.
//   node render.mjs [файл.mmd|-] [--ascii] [--svg out.svg] [--theme имя] [--themes]
import { readFileSync, writeFileSync } from 'node:fs';
import { renderMermaidASCII, renderMermaidSVG, THEMES } from 'beautiful-mermaid';

const args = process.argv.slice(2);

function takeOption(name) {
    const i = args.indexOf(name);
    if (i < 0) return undefined;
    return args.splice(i, 2)[1];
}

function takeFlag(name) {
    const i = args.indexOf(name);
    if (i >= 0) args.splice(i, 1);
    return i >= 0;
}

function fail(message, code) {
    console.error(message);
    process.exit(code);
}

if (takeFlag('--themes')) {
    console.log(Object.keys(THEMES).join('\n'));
    process.exit(0);
}

const svgOut = takeOption('--svg');
const theme = takeOption('--theme') ?? 'github-light';
const useAscii = takeFlag('--ascii');
const src = readFileSync(args[0] && args[0] !== '-' ? args[0] : 0, 'utf8');

if (svgOut && !THEMES[theme])
    fail(`нет темы ${theme}; список: --themes`, 2);

try {
    if (svgOut) {
        writeFileSync(svgOut, renderMermaidSVG(src, THEMES[theme]));
        console.error(`записано: ${svgOut}`);
    } else {
        console.log(renderMermaidASCII(src, { useAscii, colorMode: 'none' }));
    }
} catch (e) {
    fail(`ошибка Mermaid: ${e.message}`, 1);
}
