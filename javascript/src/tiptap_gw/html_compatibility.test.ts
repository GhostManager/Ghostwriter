import assert from "node:assert/strict";
import { Mapping, StepMap } from "@tiptap/pm/transform";
import { mapCommentRange } from "./comment_range";

import type { JSONContent } from "@tiptap/core";
import { generateHTML, generateJSON } from "@tiptap/html/server";
import { Doc } from "yjs";
import { htmlToYjs, yjsToHtml } from "../collab_server/yjs_converters";

import { createGhostwriterExtensions } from ".";

function walk(node: JSONContent): JSONContent[] {
    return [node, ...(node.content || []).flatMap(walk)];
}

const extensions = createGhostwriterExtensions({ undoRedo: true });
const legacyHtml = `
    <h2 id="access-path">Access path</h2>
    <p class="right">
        <span class="bold italic underline">Operator note</span>
        <span style="color: #50b071; font-family: Arial, sans-serif; font-size: 14pt">preserved formatting</span>
    </p>
    <p class="full">
        <del>retired</del> <sub>sub</sub> <sup>sup</sup>
        <span class="code">inline code</span>
        <span class="highlight" style="background-color: yellow">highlight</span>
        AT&amp;T&nbsp;operator
    </p>
    <blockquote class="blockquote">Keep this context visible.</blockquote>
    <ul><li>Parent<ul><li>Nested task</li></ul></li></ul>
    <ol><li>First</li><li>Second</li></ol>
    <pre class="rich-code"><code>whoami /all</code></pre>
    <p><a href="https://example.test/path?q=1">Safe link</a></p>
    <hr>
    <div class="page-break"></div>
    <table class="table table-sm table-striped table-bordered right"
           style="border-collapse: collapse; width: 85%; border-style: solid; border-width: 1px">
        <caption>Observed systems</caption>
        <thead><tr class="tablerow1"><th style="background-color: #d3d3d3">Host</th><th>Role</th></tr></thead>
        <tbody><tr><td colspan="2">dc01.example.test</td></tr></tbody>
    </table>
    <div class="richtext-evidence" data-evidence-id="42"></div>
    <div data-gw-image="CLIENT_LOGO"></div>
`;

const json = generateJSON(legacyHtml, extensions);
const nodes = walk(json);
const output = generateHTML(json, extensions);

assert.equal(
    nodes.find((node) => node.type === "gwheading")?.attrs?.bookmark,
    "access-path"
);
assert.equal(
    nodes.find((node) => node.type === "paragraph")?.attrs?.textAlign,
    "right"
);
assert.ok(
    nodes.some(
        (node) =>
            node.type === "paragraph" && node.attrs?.textAlign === "justify"
    )
);

const operatorNote = nodes.find((node) => node.text === "Operator note");
assert.deepEqual(
    new Set((operatorNote?.marks || []).map((mark) => mark.type)),
    new Set(["bold", "italic", "underline"])
);

const legacyStyle = nodes.find((node) => node.text === "preserved formatting");
assert.ok(
    legacyStyle?.marks?.some(
        (mark) =>
            mark.type === "legacyTextStyle" && mark.attrs?.fontSize === "14pt"
    )
);
assert.ok(
    legacyStyle?.marks?.some(
        (mark) =>
            mark.type === "color" ||
            (mark.type === "legacyTextStyle" && mark.attrs?.color === "#50b071")
    )
);

for (const [text, mark] of [
    ["retired", "strike"],
    ["sub", "subscript"],
    ["sup", "superscript"],
    ["inline code", "code"],
    ["highlight", "highlight"],
]) {
    assert.ok(
        nodes
            .find((node) => node.text === text)
            ?.marks?.some((candidate) => candidate.type === mark),
        `Expected ${mark} to survive legacy HTML parsing`
    );
}
assert.ok(nodes.some((node) => node.text?.includes("AT&T\u00a0operator")));

for (const requiredType of [
    "blockquote",
    "bulletList",
    "orderedList",
    "codeBlock",
    "horizontalRule",
    "pageBreak",
    "tableWithCaption",
    "evidence",
    "gwImage",
]) {
    assert.ok(
        nodes.some((node) => node.type === requiredType),
        `Expected ${requiredType} to survive legacy HTML parsing`
    );
}

assert.equal(nodes.find((node) => node.type === "evidence")?.attrs?.id, "42");
assert.equal(
    nodes.find((node) => node.type === "gwImage")?.attrs?.imgName,
    "CLIENT_LOGO"
);
assert.equal(
    nodes.find((node) => node.type === "table")?.attrs?.style,
    "border-collapse: collapse; width: 85%; border-style: solid; border-width: 1px"
);
assert.ok(
    nodes.some(
        (node) =>
            node.type === "tableHeader" &&
            ["#d3d3d3", "rgb(211, 211, 211)"].includes(
                String(node.attrs?.bgColor)
            )
    )
);

assert.match(output, /data-bookmark="access-path"/);
assert.match(output, /font-family: Arial, sans-serif/);
assert.match(output, /font-size: 14pt/);
assert.match(output, /data-evidence-id="42"/);
assert.match(output, /data-gw-image="CLIENT_LOGO"/);
assert.doesNotMatch(output, /<img\b/i);

const unsafeLinkJson = generateJSON(
    '<p><a href="javascript:alert(1)">unsafe</a></p>',
    extensions
);
const unsafeOutput = generateHTML(unsafeLinkJson, extensions);
assert.doesNotMatch(unsafeOutput, /javascript:/i);

console.log("Ghostwriter legacy HTML compatibility checks passed.");

// Comment marks must preserve their text and metadata across server serialization.
const commentEntries = [
    {
        author: "Unknown",
        comment: "Review this",
        timestamp: "2026-11-06T12:00:00Z",
    },
];
for (const resolved of [false, true]) {
    const marked = {
        type: "doc",
        content: [
            {
                type: "paragraph",
                content: [
                    {
                        type: "text",
                        text: "Commented text",
                        marks: [
                            {
                                type: "gwComment",
                                attrs: { comments: commentEntries, resolved },
                            },
                        ],
                    },
                ],
            },
        ],
    };
    const html = generateHTML(marked, extensions);
    assert.ok(html.includes("Commented text"));
    const roundTrip = walk(generateJSON(html, extensions)).find(
        (n) => n.text === "Commented text"
    );
    assert.deepEqual(
        { ...roundTrip?.marks?.find((m) => m.type === "gwComment")?.attrs },
        { comments: commentEntries, resolved }
    );
}

// Both comment marks must survive the collaboration server's HTML storage.
const concurrentReplies = ["Alice", "Bob"].map((author) => [
    ...commentEntries,
    { author, comment: `${author}'s reply`, timestamp: "2026-11-06T12:01:00Z" },
]);
const [aliceMark, bobMark] = concurrentReplies.map((entries) =>
    encodeURIComponent(JSON.stringify(entries))
);
const sharedDoc = new Doc();
const sharedFragment = sharedDoc.getXmlFragment("comments");
htmlToYjs(
    `<p><span data-gw-comments="${aliceMark}"><span data-gw-comments="${bobMark}">Concurrent replies</span></span></p>`,
    sharedFragment
);
const reloadedDoc = new Doc();
const reloadedFragment = reloadedDoc.getXmlFragment("comments");
htmlToYjs(yjsToHtml(sharedFragment), reloadedFragment);
const storedText = walk(
    generateJSON(yjsToHtml(reloadedFragment), extensions)
).find((node) => node.text === "Concurrent replies");
assert.deepEqual(
    storedText?.marks
        ?.filter((mark) => mark.type === "gwComment")
        .map((mark) => mark.attrs?.comments)
        .sort((first, second) =>
            first[first.length - 1].author.localeCompare(
                second[second.length - 1].author
            )
        ),
    concurrentReplies
);
const evidenceCommentFragment = sharedDoc.getXmlFragment("evidence-comments");
const captionFragment = sharedDoc.getXmlFragment("caption-comments");
const captionEntry = commentEntries[0];
htmlToYjs(
    `<div data-gw-caption="figure" data-gw-caption-insertion="caption-1" data-gw-caption-comments-resolved>Before <strong>the figure</strong><span hidden data-gw-caption-comment="${encodeURIComponent(JSON.stringify([captionEntry]))}"></span></div>`,
    captionFragment
);
const captionHtml = yjsToHtml(captionFragment);
const savedCaption = walk(generateJSON(captionHtml, extensions)).find(
    (node) => node.type === "caption"
);
assert.equal(savedCaption?.attrs?.insertionId, "caption-1");
assert.equal(savedCaption?.attrs?.commentsResolved, true);
assert.equal(
    savedCaption?.content
        ?.filter((node) => node.type === "text")
        .map((node) => node.text)
        .join(""),
    "Before the figure"
);
assert.deepEqual(
    savedCaption?.content?.find((node) => node.type === "captionComment")?.attrs
        ?.entry,
    captionEntry
);
const firstEvidenceEntry = encodeURIComponent(JSON.stringify(commentEntries));
htmlToYjs(
    `<div class="richtext-evidence" data-evidence-id="42" data-gw-evidence-insertion="first-placement" data-gw-evidence-comments-resolved><div hidden data-gw-evidence-comment="${firstEvidenceEntry}"></div></div><div class="richtext-evidence" data-evidence-id="42"></div>`,
    evidenceCommentFragment
);
const evidenceHtml = yjsToHtml(evidenceCommentFragment);
const savedEvidence = walk(generateJSON(evidenceHtml, extensions)).filter(
    (node) => node.type === "evidence"
);
assert.deepEqual(
    savedEvidence.map((node) => node.attrs?.commentsResolved),
    [true, false]
);
assert.deepEqual(
    savedEvidence.map((node) => node.attrs?.insertionId),
    ["first-placement", null]
);
assert.deepEqual(
    savedEvidence[0].content?.map((node) => node.attrs?.entry),
    commentEntries
);
assert.equal(savedEvidence[1].content?.length ?? 0, 0);
assert.match(
    evidenceHtml,
    /<div[^>]*data-gw-evidence-comment="[^"]+"[^>]*hidden/
);
sharedDoc.destroy();
reloadedDoc.destroy();

// These mappings also occur when a collaborator edits while the dialog is open.
const target = { from: 5, to: 10 };
assert.deepEqual(
    mapCommentRange(target, new Mapping([new StepMap([1, 0, 3])])),
    { from: 8, to: 13 }
);
assert.deepEqual(
    mapCommentRange(target, new Mapping([new StepMap([7, 0, 3])])),
    { from: 5, to: 13 }
);
assert.deepEqual(
    mapCommentRange(target, new Mapping([new StepMap([5, 0, 3])])),
    { from: 8, to: 13 }
);
assert.deepEqual(
    mapCommentRange(target, new Mapping([new StepMap([10, 0, 3])])),
    target
);
assert.deepEqual(
    mapCommentRange(target, new Mapping([new StepMap([1, 2, 0])])),
    { from: 3, to: 8 }
);
assert.equal(
    mapCommentRange(target, new Mapping([new StepMap([5, 5, 0])])),
    null
);
assert.equal(
    mapCommentRange(null, new Mapping([new StepMap([1, 0, 5])])),
    null
);
