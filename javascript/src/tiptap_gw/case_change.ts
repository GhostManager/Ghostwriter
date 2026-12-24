import { Extension } from "@tiptap/core";
import type { Mark } from "@tiptap/pm/model";
import { Plugin, PluginKey } from "@tiptap/pm/state";

// Track a title step that left the selected text visually unchanged.
const titleStep = new PluginKey<boolean>("caseChangeTitleStep");

function uppercase(text: string): string {
    // Preserve sharp S and Armenian ech-yiwn when changing case in names.
    return text.replace(/[^ßև]+/gu, (part) => part.toUpperCase());
}

export type CaseType = "lower" | "upper" | "cycle";

declare module "@tiptap/core" {
    interface Commands<ReturnType> {
        caseChange: {
            changeCase: (newCase: CaseType) => ReturnType;
        };
    }
}

type TextRun = {
    text: string;
    from: number;
    to: number;
    marks: readonly Mark[];
};

function lowercaseRuns(runs: TextRun[]): string[] {
    const lower: string[] = [];
    for (let start = 0; start < runs.length; ) {
        let end = start + 1;
        while (end < runs.length && runs[end - 1].to === runs[end].from) {
            end++;
        }
        const group = runs.slice(start, end);
        const text = group
            .map((run) => run.text)
            .join("")
            .toLowerCase();
        let offset = 0;
        for (const run of group) {
            // Default Unicode lowercasing uses context for final sigma, but
            // its two lowercase forms have the same UTF-16 length.
            const length = run.text.toLowerCase().length;
            lower.push(text.slice(offset, offset + length));
            offset += length;
        }
        start = end;
    }
    return lower;
}

// UnicodeData and SpecialCasing define distinct title forms for these
// digraphs and Greek letters with iota subscript. JS exposes only upper/lower.
const distinctTitleForms = new Map(
    "ǅ ǈ ǋ ǲ ᾈ ᾉ ᾊ ᾋ ᾌ ᾍ ᾎ ᾏ ᾘ ᾙ ᾚ ᾛ ᾜ ᾝ ᾞ ᾟ ᾨ ᾩ ᾪ ᾫ ᾬ ᾭ ᾮ ᾯ ᾼ ῌ ῼ Ὰͅ Άͅ ᾼ͂ Ὴͅ Ήͅ ῌ͂ Ὼͅ Ώͅ ῼ͂"
        .split(" ")
        .map((title) => [title.toLowerCase().normalize("NFC"), title] as const)
);

function capitalizeInitial(character: string): string {
    // Georgian Mkhedruli has uppercase forms, but no initial capitals.
    if (/[ა-ჿ]/u.test(character)) return character;
    const title = distinctTitleForms.get(character);
    if (title) return title;
    // An initial ligature can expand into several letters.
    return uppercase(character).replace(
        /(\p{Lu})(.*)/u,
        (_, first: string, rest: string) => first + rest.toLowerCase()
    );
}

const CaseChange = Extension.create({
    name: "caseChange",
    addProseMirrorPlugins() {
        return [
            new Plugin({
                key: titleStep,
                state: {
                    init: () => false,
                    apply(tr, previous, oldState) {
                        return (
                            tr.getMeta(titleStep) ??
                            (previous &&
                                !tr.docChanged &&
                                tr.selection.eq(oldState.selection))
                        );
                    },
                },
            }),
        ];
    },
    addKeyboardShortcuts() {
        return {
            "Shift-F3": () => this.editor.commands.changeCase("cycle"),
        };
    },
    addCommands() {
        return {
            changeCase:
                (newCase: CaseType) =>
                ({ editor, tr, dispatch }) => {
                    if (!editor.isEditable) return false;
                    const { doc, selection } = tr;
                    const runs: TextRun[] = [];
                    // Table cell selections can list the active cell first.
                    const ranges = [...selection.ranges].sort(
                        (a, b) => a.$from.pos - b.$from.pos
                    );
                    for (const range of ranges) {
                        doc.nodesBetween(
                            range.$from.pos,
                            range.$to.pos,
                            (node, pos) => {
                                if (!node.type.isText) {
                                    return true;
                                }
                                const from = Math.max(pos, range.$from.pos);
                                const to = Math.min(
                                    pos + node.nodeSize,
                                    range.$to.pos
                                );
                                if (from < to) {
                                    runs.push({
                                        text: node.text!.slice(
                                            from - pos,
                                            to - pos
                                        ),
                                        from,
                                        to,
                                        marks: node.marks,
                                    });
                                }
                                return false;
                            }
                        );
                    }

                    if (runs.length === 0) {
                        return false;
                    }
                    if (!dispatch) {
                        return true;
                    }

                    const lower = lowercaseRuns(runs);
                    const upper = runs.map(({ text }) => uppercase(text));
                    let replacements = newCase === "upper" ? upper : lower;

                    tr.setMeta(titleStep, false);
                    if (newCase === "cycle") {
                        let inWord = false;
                        const title = lower.map((text, index) => {
                            // Adjacent runs can belong to the same word when marks change.
                            if (runs[index - 1]?.to !== runs[index].from) {
                                inWord = false;
                            }
                            return Array.from(text, (character) => {
                                const capitalize =
                                    !inWord && /\p{L}/u.test(character);
                                inWord =
                                    /[\p{L}\p{M}\p{N}]/u.test(character) ||
                                    (inWord && /['’]/.test(character));
                                return capitalize
                                    ? capitalizeInitial(character)
                                    : character;
                            }).join("");
                        });
                        const isLower = runs.every(
                            ({ text }, i) => text === lower[i]
                        );
                        const isTitle = runs.every(
                            ({ text }, i) => text === title[i]
                        );
                        if (isLower) {
                            const pendingTitle =
                                isTitle && !titleStep.getState(editor.state);
                            tr.setMeta(titleStep, pendingTitle);
                            replacements =
                                isTitle && !pendingTitle ? upper : title;
                        } else if (
                            isTitle &&
                            runs.some(({ text }, i) => text !== upper[i])
                        ) {
                            replacements = upper;
                        }
                    }

                    // Work backwards so length changes never shift the remaining ranges.
                    for (let index = runs.length - 1; index >= 0; index--) {
                        const { text, from, to, marks } = runs[index];
                        const replacement = replacements[index];
                        if (text === replacement) {
                            continue;
                        }
                        tr.replaceWith(
                            from,
                            to,
                            doc.type.schema.text(replacement, marks)
                        );
                    }
                    return true;
                },
        };
    },
});
export default CaseChange;
