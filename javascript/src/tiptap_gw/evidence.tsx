import { mergeAttributes, Node, NodeViewProps } from "@tiptap/core";
import {
    Fragment,
    Slice,
    type Node as ProseMirrorNode,
} from "@tiptap/pm/model";
import { NodeSelection, Plugin, Selection } from "@tiptap/pm/state";
import { dropPoint } from "@tiptap/pm/transform";
import { NodeViewWrapper, ReactNodeViewRenderer } from "@tiptap/react";
import React, { useContext, useState, type ComponentType } from "react";
import ReactModal from "react-modal";
import { parseComments } from "./comment";

declare module "@tiptap/core" {
    interface Commands<ReturnType> {
        evidence: {
            setEvidence: (options: { id: number }) => ReturnType;
        };
    }
}

type EvidenceOptions = {};

export function createObjectInsertionId(): string {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
        byte.toString(16).padStart(2, "0")
    ).join("");
}
export type CommentableObject = "evidence" | "caption";

export function commentableObject(
    node: ProseMirrorNode
): CommentableObject | undefined {
    const name = node.type.name;
    return name === "evidence" || name === "caption" ? name : undefined;
}

export function objectCommentAttributes(prefix: string) {
    return {
        insertionId: {
            default: null,
            parseHTML: (element: HTMLElement) =>
                element.getAttribute(`${prefix}-insertion`),
            renderHTML: ({ insertionId }: { insertionId?: string }) =>
                insertionId ? { [`${prefix}-insertion`]: insertionId } : {},
        },
        commentsResolved: {
            default: false,
            parseHTML: (element: HTMLElement) =>
                element.hasAttribute(`${prefix}-comments-resolved`),
            renderHTML: ({
                commentsResolved,
            }: {
                commentsResolved?: boolean;
            }) =>
                commentsResolved ? { [`${prefix}-comments-resolved`]: "" } : {},
        },
    };
}

export const EvidenceComment = Node.create({
    name: "evidenceComment",

    addAttributes() {
        return {
            entry: {
                default: null,
                renderHTML: ({ entry }) => ({
                    "data-gw-evidence-comment": encodeURIComponent(
                        JSON.stringify([entry])
                    ),
                }),
            },
        };
    },

    renderHTML({ HTMLAttributes }) {
        return ["div", { ...HTMLAttributes, hidden: "" }];
    },
});

export type ObjectCommentControlProps = NodeViewProps & { editable: boolean };

export const ObjectCommentControl = React.createContext<{
    Control: ComponentType<ObjectCommentControlProps>;
    editable: boolean;
} | null>(null);

const Evidence = Node.create<EvidenceOptions>({
    name: "evidence",
    group: "block",
    content: "evidenceComment*",
    atom: true,
    isolating: true,
    draggable: true,

    addAttributes() {
        return {
            id: {
                default: null,
                parseHTML: (el) => el.getAttribute("data-evidence-id"),
                renderHTML: (attrs) => ({
                    "data-evidence-id": attrs.id,
                }),
            },
            ...objectCommentAttributes("data-gw-evidence"),
        };
    },

    parseHTML() {
        return [
            {
                tag: "div",
                getAttrs: (node) =>
                    node.classList.contains("richtext-evidence") && null,
                getContent: (element, schema) =>
                    Fragment.fromArray(
                        Array.from((element as Element).children).flatMap(
                            (child) =>
                                parseComments(
                                    child.getAttribute(
                                        "data-gw-evidence-comment"
                                    )
                                )
                                    .slice(0, 1)
                                    .map((entry) =>
                                        schema.nodes.evidenceComment.create({
                                            entry,
                                        })
                                    )
                        )
                    ),
            },
        ];
    },

    renderText({ node }) {
        return node.attrs.name ? "Evidence " + node.attrs.name : "Evidence";
    },

    renderHTML({ HTMLAttributes }) {
        return [
            "div",
            mergeAttributes(
                {
                    class: "richtext-evidence",
                },
                HTMLAttributes
            ),
            0,
        ];
    },

    addNodeView() {
        return ReactNodeViewRenderer(EvidenceView);
    },

    addCommands() {
        return {
            setEvidence:
                (options) =>
                ({ commands }) =>
                    commands.insertContent({
                        type: this.name,
                        attrs: {
                            ...options,
                            insertionId: createObjectInsertionId(),
                        },
                    }),
        };
    },

    addProseMirrorPlugins() {
        function identifyPastedObjects(content: Fragment): Fragment {
            const nodes: ProseMirrorNode[] = [];
            content.forEach((node) => {
                if (commentableObject(node)) {
                    const children: ProseMirrorNode[] = [];
                    node.forEach((child) => {
                        if (
                            !["evidenceComment", "captionComment"].includes(
                                child.type.name
                            )
                        )
                            children.push(child);
                    });
                    nodes.push(
                        node.type.create(
                            {
                                ...node.attrs,
                                insertionId: createObjectInsertionId(),
                                commentsResolved: false,
                            },
                            Fragment.fromArray(children),
                            node.marks
                        )
                    );
                } else {
                    nodes.push(
                        node.isLeaf
                            ? node
                            : node.copy(identifyPastedObjects(node.content))
                    );
                }
            });
            return Fragment.fromArray(nodes);
        }
        return [
            new Plugin({
                props: {
                    handleDrop(view, event, slice, moved) {
                        // ProseMirror decides whether an internal drag is a move
                        // using the modifier at drop time.
                        if (moved || !view.dragging) return false;
                        let hasObject = false;
                        slice.content.descendants((node) => {
                            if (commentableObject(node)) hasObject = true;
                        });
                        if (!hasObject) return false;
                        const target = view.posAtCoords({
                            left: event.clientX,
                            top: event.clientY,
                        });
                        if (!target) return false;
                        const copy = new Slice(
                            identifyPastedObjects(slice.content),
                            slice.openStart,
                            slice.openEnd
                        );
                        const pos =
                            dropPoint(view.state.doc, target.pos, copy) ??
                            target.pos;
                        const tr = view.state.tr.replaceRange(pos, pos, copy);
                        if (tr.docChanged) {
                            const end = tr.mapping.map(pos);
                            const inserted = tr.doc.resolve(end).nodeBefore;
                            tr.setSelection(
                                inserted &&
                                    commentableObject(inserted) &&
                                    copy.size === inserted.nodeSize
                                    ? NodeSelection.create(
                                          tr.doc,
                                          end - inserted.nodeSize
                                      )
                                    : Selection.near(tr.doc.resolve(end), -1)
                            );
                            view.focus();
                            view.dispatch(tr.setMeta("uiEvent", "drop"));
                        }
                        return true;
                    },
                    transformPasted(slice, view) {
                        if (view.dragging) return slice;
                        return new Slice(
                            identifyPastedObjects(slice.content),
                            slice.openStart,
                            slice.openEnd
                        );
                    },
                },
            }),
        ];
    },

    addKeyboardShortcuts() {
        return {
            "Mod-Shift-d": () =>
                this.editor.view.dom.dispatchEvent(
                    new CustomEvent("openevidencemodal")
                ),
        };
    },
});

export type Evidence = {
    id: number;
    friendlyName: string;
    caption: string;
    document: string;
};

export type Evidences = {
    evidence: Evidence[];
    uploadUrl: string;
    poll: () => Promise<void>;
};

export const EvidencesContext = React.createContext<Evidences | null>(null);

const TEXT_EXTENSIONS = [".txt", ".log", ".md"];
const IMAGE_EXTENSIONS = [".png", ".jpg", ".jpeg"];

// Custom hook to fetch text content of an evidence if it's a text file
function useTextContent(id: number, isText: boolean): string | null {
    const [content, setContent] = React.useState<string | null>(null);
    React.useEffect(() => {
        if (!isText) return;
        fetch("/reporting/evidence/download/" + id)
            .then((r) => {
                if (!r.ok) throw new Error(r.statusText);
                return r.text();
            })
            .then(setContent)
            .catch(() => setContent(null));
    }, [id, isText]);
    return content;
}

function EvidenceView(props: NodeViewProps) {
    const controls = useContext(ObjectCommentControl);
    const commentControl = controls && (
        <controls.Control {...props} editable={controls.editable} />
    );
    const id = parseInt(props.node.attrs.id);
    const ghostwriterEvidences = useContext(EvidencesContext);
    const evidence =
        ghostwriterEvidences &&
        ghostwriterEvidences.evidence.find((v) => v.id === id);
    const normalizedDocument = evidence?.document.toLowerCase() ?? "";

    const [lightboxOpen, setLightboxOpen] = useState(false);

    const isImage =
        !!evidence &&
        IMAGE_EXTENSIONS.some((ext) => normalizedDocument.endsWith(ext));
    const isText =
        !!evidence &&
        TEXT_EXTENSIONS.some((ext) => normalizedDocument.endsWith(ext));
    const textContent = useTextContent(id, isText);

    if (!evidence) {
        return (
            <NodeViewWrapper
                className="richtext-evidence"
                contentEditable={false}
            >
                <span
                    className="richtext-evidence-missing"
                    data-drag-handle
                    draggable={props.editor.isEditable}
                >
                    « Evidence Missing »
                </span>
                {commentControl}
            </NodeViewWrapper>
        );
    }

    let preview = null;
    if (isImage) {
        const url = "/reporting/evidence/download/" + evidence.id;
        preview = (
            <>
                <img src={url} onClick={() => setLightboxOpen(true)} />
                <ReactModal
                    isOpen={lightboxOpen}
                    onRequestClose={() => setLightboxOpen(false)}
                    contentLabel="Lightbox"
                    className="rich-text-lightbox"
                >
                    <img src={url} />
                </ReactModal>
            </>
        );
    } else if (isText) {
        preview = (
            <pre className="richtext-evidence-text">
                <code>{textContent === null ? "Loading…" : textContent}</code>
            </pre>
        );
    }

    return (
        <NodeViewWrapper className="richtext-evidence" contentEditable={false}>
            <span
                className="richtext-evidence-name"
                data-drag-handle
                draggable={props.editor.isEditable}
            >
                {evidence.friendlyName}
            </span>
            {preview}
            <span className="richtext-evidence-caption">
                {"Evidence: " + evidence.caption}
            </span>
            {commentControl}
        </NodeViewWrapper>
    );
}

export default Evidence;
