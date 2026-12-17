import { Node, NodeViewProps } from "@tiptap/core";
import { isChangeOrigin } from "@tiptap/extension-collaboration";
import type { Node as ProseMirrorNode } from "@tiptap/pm/model";
import { NodeSelection, Plugin } from "@tiptap/pm/state";
import { useContext } from "react";
import {
    NodeViewContent,
    NodeViewWrapper,
    ReactNodeViewRenderer,
} from "@tiptap/react";
import { parseComments } from "./comment";
import {
    createObjectInsertionId,
    objectCommentAttributes,
    ObjectCommentControl,
} from "./evidence";

declare module "@tiptap/core" {
    interface Commands<ReturnType> {
        caption: {
            setCaption: (name: string) => ReturnType;
        };
    }
}

export const CaptionComment = Node.create({
    name: "captionComment",
    inline: true,
    atom: true,
    selectable: false,

    addAttributes() {
        return {
            entry: {
                default: null,
                parseHTML: (element) =>
                    parseComments(
                        element.getAttribute("data-gw-caption-comment")
                    )[0] ?? null,
                renderHTML: ({ entry }) => ({
                    "data-gw-caption-comment": encodeURIComponent(
                        JSON.stringify([entry])
                    ),
                }),
            },
        };
    },

    parseHTML() {
        return [{ tag: "span[data-gw-caption-comment]", context: "caption/" }];
    },

    renderHTML({ HTMLAttributes }) {
        return [
            "span",
            { ...HTMLAttributes, hidden: "", contenteditable: "false" },
        ];
    },
});

const Caption = Node.create<{}>({
    name: "caption",
    priority: 110,
    group: "block",
    content: "(text | captionComment)*",
    isolating: true,
    draggable: true,

    addAttributes() {
        return {
            ref: {
                default: "",
                parseHTML: (el) => el.getAttribute("data-gw-caption"),
                renderHTML: (attrs) => ({
                    "data-gw-caption": attrs.ref,
                }),
            },
            ...objectCommentAttributes("data-gw-caption"),
        };
    },

    parseHTML() {
        return [
            {
                tag: "div",
                getAttrs: (node) =>
                    node.hasAttribute("data-gw-caption") && null,
            },
        ];
    },

    renderText() {
        return "Figure #";
    },

    renderHTML({ HTMLAttributes }) {
        return ["div", HTMLAttributes, 0];
    },

    addNodeView() {
        return ReactNodeViewRenderer(CaptionView);
    },

    addProseMirrorPlugins() {
        const type = this.type;
        return [
            new Plugin({
                appendTransaction(transactions, previous, current) {
                    if (
                        !transactions.some((tr) => tr.docChanged) ||
                        transactions.some(
                            (tr) =>
                                isChangeOrigin(tr) ||
                                tr.getMeta("gw-object-comment")
                        )
                    )
                        return null;

                    // Replacing the caption text can select its hidden comment nodes.
                    // Keep those entries when the caption itself survives the edit.
                    const saved = new Map<string, ProseMirrorNode[]>();
                    previous.doc.descendants((node) => {
                        if (node.type !== type || !node.attrs.insertionId)
                            return;
                        const comments: ProseMirrorNode[] = [];
                        node.forEach((child) => {
                            if (child.type.name === "captionComment")
                                comments.push(child);
                        });
                        if (comments.length)
                            saved.set(node.attrs.insertionId, comments);
                        return false;
                    });
                    const tr = current.tr;
                    current.doc.descendants((node, pos) => {
                        if (node.type !== type) return;
                        const comments =
                            saved.get(node.attrs.insertionId) ?? [];
                        const currentComments: ProseMirrorNode[] = [];
                        node.forEach((child, offset) => {
                            if (child.type.name !== "captionComment") return;
                            currentComments.push(child.mark([]));
                            if (child.marks.length) {
                                const start = tr.mapping.map(pos + 1 + offset);
                                tr.removeMark(start, start + child.nodeSize);
                            }
                        });
                        const missing = comments.filter(
                            (comment) =>
                                !currentComments.some((entry) =>
                                    entry.eq(comment.mark([]))
                                )
                        );
                        if (missing.length)
                            tr.insert(
                                tr.mapping.map(pos + node.nodeSize - 1),
                                missing.map((comment) => comment.mark([]))
                            );
                        return false;
                    });
                    return tr.docChanged
                        ? tr.setMeta("addToHistory", false)
                        : null;
                },
            }),
        ];
    },

    addKeyboardShortcuts() {
        const inCaption = () => {
            const selection = this.editor.state.selection;
            return (
                selection.$from.parent.type === this.type ||
                selection.$to.parent.type === this.type ||
                (selection instanceof NodeSelection &&
                    selection.node.type === this.type)
            );
        };
        return { Enter: inCaption, "Shift-Enter": inCaption };
    },

    addCommands() {
        return {
            setCaption:
                (ref) =>
                ({ commands }) =>
                    commands.insertContent({
                        type: this.name,
                        attrs: { ref, insertionId: createObjectInsertionId() },
                        content: [
                            {
                                type: "text",
                                text: "Caption",
                            },
                        ],
                    }),
        };
    },
});

function CaptionView(props: NodeViewProps) {
    const controls = useContext(ObjectCommentControl);
    return (
        <NodeViewWrapper className="richtext-evidence">
            <div className="gw-caption-header" contentEditable={false}>
                <div className="richtext-evidence-prefix">
                    Figure #
                    {props.node.attrs.ref ? (
                        <>
                            {" "}
                            (<code>{props.node.attrs.ref}</code>)
                        </>
                    ) : null}
                    :
                </div>
                {controls && (
                    <controls.Control {...props} editable={controls.editable} />
                )}
            </div>
            <NodeViewContent className="richtext-evidence-text-field" />
            <div className="richtext-evidence-help small text-muted">
                Enter caption text above
            </div>
        </NodeViewWrapper>
    );
}

export default Caption;
