import { faXmark } from "@fortawesome/free-solid-svg-icons/faXmark";
import { faComment } from "@fortawesome/free-solid-svg-icons/faComment";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { Editor } from "@tiptap/core";
import type { Mark, MarkType, Node as ProseMirrorNode } from "@tiptap/pm/model";
import { NodeSelection } from "@tiptap/pm/state";
import { useEditorState } from "@tiptap/react";
import {
    useCallback,
    useContext,
    useEffect,
    useId,
    useLayoutEffect,
    useMemo,
    useRef,
    useState,
} from "react";
import { createPortal } from "react-dom";
import ReactModal from "react-modal";
import { parseComments, type CommentEntry } from "../../../tiptap_gw/comment";
import { mapCommentRange } from "../../../tiptap_gw/comment_range";
import {
    commentableObject,
    createObjectInsertionId,
    type CommentableObject,
    EvidencesContext,
    type ObjectCommentControlProps,
} from "../../../tiptap_gw/evidence";
import { bindEditorView } from "./editor_view";

function getCurrentUsername(): string {
    return (
        document.getElementById("yjs-username")?.textContent?.trim() ??
        "Unknown"
    );
}

function commentKey(entry: CommentEntry): string {
    return JSON.stringify([entry.author, entry.timestamp]);
}

function findObjectInsertion(doc: ProseMirrorNode, insertionId: string) {
    const matches: { node: ProseMirrorNode; position: number }[] = [];
    doc.descendants((node, position) => {
        if (!commentableObject(node)) return;
        if (node.attrs.insertionId === insertionId)
            matches.push({ node, position });
        return false;
    });
    return matches.length === 1 ? matches[0] : undefined;
}

function readObjectComments(node: ProseMirrorNode): CommentEntry[] {
    const comments: CommentEntry[] = [];
    node.forEach((child) => {
        if (child.attrs.entry) comments.push(child.attrs.entry);
    });
    return comments.sort(
        (first, second) =>
            first.timestamp.localeCompare(second.timestamp) ||
            commentKey(first).localeCompare(commentKey(second))
    );
}

// Each reply has its own Yjs element, so simultaneous replies can merge.
function updateObjectThread(
    editor: Editor,
    { node, position }: { node: ProseMirrorNode; position: number },
    opened: CommentEntry[],
    draft: CommentEntry[],
    reply: CommentEntry | null,
    action: "save" | "toggle" | "remove",
    resolved: boolean
) {
    const { schema, tr } = editor.state;

    const prior = new Map(opened.map((entry) => [commentKey(entry), entry]));
    const edits = new Map(draft.map((entry) => [commentKey(entry), entry]));
    const start = position + 1;
    node.forEach((child, offset) => {
        const entry = child.attrs.entry as CommentEntry | null;
        if (!entry) return;
        const key = entry ? commentKey(entry) : "";
        const before = prior.get(key);
        const after = edits.get(key);
        const pos = tr.mapping.map(start + offset);
        if (action === "remove" || (before && !after)) {
            tr.delete(pos, pos + child.nodeSize);
        } else if (before && after && before.comment !== after.comment) {
            tr.setNodeAttribute(pos, "entry", after);
        }
    });
    if (reply) {
        tr.insert(
            tr.mapping.map(start + node.content.size),
            schema.nodes[
                node.type.name === "caption"
                    ? "captionComment"
                    : "evidenceComment"
            ].create({ entry: reply })
        );
    }
    const hasComments = !!tr.doc.nodeAt(position)?.childCount;
    const nextResolved =
        hasComments &&
        (action === "toggle" ? !resolved : node.attrs.commentsResolved);
    if (nextResolved !== node.attrs.commentsResolved) {
        tr.setNodeAttribute(position, "commentsResolved", nextResolved);
    }
    if (tr.docChanged)
        editor.view.dispatch(tr.setMeta("gw-object-comment", true));
    return true;
}

function matchingCommentMarks(
    marks: readonly Mark[],
    markType: MarkType,
    entryKeys: ReadonlySet<string>
): Mark[] {
    return marks.filter(
        (mark) =>
            mark.type === markType &&
            (mark.attrs.comments as CommentEntry[]).some((entry) =>
                entryKeys.has(commentKey(entry))
            )
    );
}

function readThread(marks: Mark[]) {
    // Yjs retains overlapping versions of the mark when both users save
    // before syncing. They describe one thread and can share many entries.
    const entries = new Map<string, CommentEntry>();
    for (const mark of marks) {
        for (const entry of mark.attrs.comments as CommentEntry[]) {
            entries.set(commentKey(entry), entry);
        }
    }
    return {
        comments: [...entries.values()].sort(
            (first, second) =>
                first.timestamp.localeCompare(second.timestamp) ||
                commentKey(first).localeCompare(commentKey(second))
        ),
        resolved:
            marks.length > 0 && marks.every((mark) => mark.attrs.resolved),
    };
}

function readSelectedThread(editor: Editor) {
    const { doc, schema, selection } = editor.state;
    const attrs = editor.getAttributes("gwComment");
    const entries = (attrs.comments as CommentEntry[] | undefined) ?? [];
    return readThread(
        matchingCommentMarks(
            doc.nodeAt(selection.from)?.marks ?? [],
            schema.marks.gwComment,
            new Set(entries.map(commentKey))
        )
    );
}

type TextThread = { from: number; to: number; marks: Mark[] };

function collectTextThreads(
    doc: ProseMirrorNode,
    markType: MarkType
): TextThread[] {
    const threads = new Set<TextThread>();
    let previous = new Map<string, TextThread>();
    doc.descendants((node, from) => {
        if (!node.isInline) {
            if (node.isAtom) {
                previous.clear();
                return false;
            }
            return;
        }
        if (node.type.name === "captionComment") return false;
        const current = new Map<string, TextThread>();
        for (const mark of node.marks) {
            if (mark.type !== markType) continue;
            const entries = (mark.attrs.comments as CommentEntry[]).map(
                commentKey
            );
            if (!entries.length) continue;
            // Formatting can split a thread across nodes, and Yjs can produce
            // overlapping versions of a mark. Shared entries identify the thread.
            const neighbors = new Set(
                entries.flatMap((key) => {
                    const thread = current.get(key) ?? previous.get(key);
                    return thread ? [thread] : [];
                })
            );
            const thread = neighbors.values().next().value ?? {
                from,
                to: from + node.nodeSize,
                marks: [],
            };
            thread.to = from + node.nodeSize;
            for (const neighbor of neighbors) {
                if (neighbor === thread) continue;
                thread.from = Math.min(thread.from, neighbor.from);
                for (const otherMark of neighbor.marks) {
                    if (!otherMark.isInSet(thread.marks))
                        thread.marks.push(otherMark);
                }
                for (const index of [previous, current]) {
                    for (const [key, candidate] of index) {
                        if (candidate === neighbor) index.set(key, thread);
                    }
                }
                threads.delete(neighbor);
            }
            if (!mark.isInSet(thread.marks)) thread.marks.push(mark);
            threads.add(thread);
            entries.forEach((key) => current.set(key, thread));
        }
        previous = current;
    });
    return [...threads];
}

type PaneThread = {
    from: number;
    to: number;
    evidenceId?: number;
    objectKind?: CommentableObject;
    insertionId?: string;
    comments: CommentEntry[];
    resolved: boolean;
};

function CommentsPane({
    editor,
    id,
    showResolved,
    onShowResolved,
    onClose,
    onOpenThread,
    reveal,
    toggleRef,
}: {
    editor: Editor;
    id: string;
    showResolved: boolean;
    onShowResolved: (shown: boolean) => void;
    onClose: () => void;
    onOpenThread: (thread: PaneThread) => void;
    reveal: { from: number; entry: string } | null;
    toggleRef: React.RefObject<HTMLButtonElement | null>;
}) {
    const evidence = useContext(EvidencesContext);
    const { doc, selection } = useEditorState({
        editor,
        selector: ({ editor }) => ({
            doc: editor.state.doc,
            selection: editor.state.selection,
        }),
        equalityFn: (left, right) =>
            !!right &&
            left.doc === right.doc &&
            left.selection.eq(right.selection),
    });
    const threads = useMemo(() => {
        const items: PaneThread[] = collectTextThreads(
            doc,
            editor.schema.marks.gwComment
        ).map(({ from, to, marks }) => ({ from, to, ...readThread(marks) }));
        doc.descendants((node, from) => {
            const objectKind = commentableObject(node);
            if (!objectKind) return;
            const comments = readObjectComments(node);
            if (comments.length) {
                items.push({
                    from,
                    to: from + node.nodeSize,
                    objectKind,
                    evidenceId:
                        objectKind === "evidence"
                            ? Number(node.attrs.id)
                            : undefined,
                    insertionId: node.attrs.insertionId,
                    comments,
                    resolved: node.attrs.commentsResolved,
                });
            }
            return false;
        });
        const occurrences = new Map<string, number>();
        return items
            .sort((first, second) => first.from - second.from)
            .map((thread) => {
                const identity =
                    thread.insertionId ?? commentKey(thread.comments[0]);
                // Pasted text can contain a second copy of the same comment mark.
                const occurrence = occurrences.get(identity) ?? 0;
                occurrences.set(identity, occurrence + 1);
                return {
                    ...thread,
                    key: JSON.stringify([identity, occurrence]),
                };
            });
    }, [doc, editor]);
    const visible = threads.filter(
        (thread) => showResolved || !thread.resolved
    );
    const revealed =
        reveal &&
        visible.find(
            (thread) =>
                thread.from === reveal.from &&
                thread.comments.some(
                    (entry) => commentKey(entry) === reveal.entry
                )
        );
    const list = useRef<HTMLDivElement>(null);
    const closeButton = useRef<HTMLButtonElement>(null);
    // The pane is rendered after the toolbar through a portal. Start keyboard
    // navigation in the pane instead of relying on the toolbar's tab order.
    useLayoutEffect(() => {
        closeButton.current?.focus();
    }, []);
    const focusedAction = useRef<{
        button: HTMLButtonElement;
        thread: PaneThread;
        index: number;
        action: string;
    } | null>(null);
    useLayoutEffect(() => {
        const prior = focusedAction.current;
        if (!prior) return;
        const cards = Array.from(
            list.current?.querySelectorAll("article") ?? []
        );
        if (prior.button.isConnected) {
            const index = cards.findIndex((card) =>
                card.contains(prior.button)
            );
            if (index !== -1) {
                prior.index = index;
                prior.thread = visible[index];
            }
            return;
        }
        focusedAction.current = null;
        if (document.activeElement !== document.body) return;

        const entries = new Set(prior.thread.comments.map(commentKey));
        const matches = visible.flatMap((thread, index) =>
            thread.objectKind === prior.thread.objectKind &&
            (prior.thread.insertionId
                ? thread.insertionId === prior.thread.insertionId
                : thread.comments.some((entry) =>
                      entries.has(commentKey(entry))
                  ))
                ? [index]
                : []
        );
        const index =
            matches.length === 1
                ? matches[0]
                : Math.min(prior.index, visible.length - 1);
        const card = cards[index];
        const button = card?.querySelector<HTMLButtonElement>(
            `button[data-pane-action="${prior.action}"]:not(:disabled)`
        );
        (
            button ??
            card?.querySelector<HTMLButtonElement>("button:not(:disabled)") ??
            toggleRef.current
        )?.focus();
    }, [visible, toggleRef]);
    useEffect(() => {
        const container = list.current;
        const card = container?.querySelector<HTMLElement>(
            '[aria-current="true"]'
        );
        if (!container || !card || !reveal) return;
        const bounds = container.getBoundingClientRect();
        const item = card.getBoundingClientRect();
        if (item.top < bounds.top) container.scrollTop += item.top - bounds.top;
        else if (item.bottom > bounds.bottom)
            container.scrollTop += item.bottom - bounds.bottom;
    }, [reveal]);
    const active =
        (revealed &&
        revealed.from === selection.from &&
        revealed.to === selection.to
            ? revealed
            : undefined) ??
        visible.find(
            (thread) =>
                thread.from === selection.from && thread.to === selection.to
        ) ??
        visible.find(
            (thread) =>
                selection.from >= thread.from && selection.from < thread.to
        );

    function jump(thread: PaneThread) {
        const chain = editor.chain().focus();
        if (!thread.objectKind) {
            chain.setTextSelection({ from: thread.from, to: thread.to });
        } else {
            chain.setNodeSelection(thread.from);
        }
        chain.scrollIntoView().run();
    }

    return (
        <aside
            id={id}
            className="gw-comments-pane"
            aria-label="Editor comments"
            onKeyDown={(event) => {
                if (event.key === "Escape") {
                    event.stopPropagation();
                    onClose();
                }
            }}
        >
            <div className="gw-comments-pane-header">
                <h2>Comments</h2>
                <button
                    ref={closeButton}
                    type="button"
                    aria-label="Close comments pane"
                    onClick={onClose}
                >
                    <FontAwesomeIcon icon={faXmark} aria-hidden="true" />
                </button>
                <label className="form-check">
                    <input
                        className="form-check-input"
                        type="checkbox"
                        checked={showResolved}
                        onChange={(event) =>
                            onShowResolved(event.target.checked)
                        }
                    />
                    Show resolved
                </label>
            </div>
            <div className="gw-comments-pane-list" ref={list}>
                {!visible.length && (
                    <p>
                        {threads.length
                            ? "No open comments."
                            : "No comments yet."}
                    </p>
                )}
                {visible.map((thread, index) => {
                    const first = thread.comments[0];
                    const excerpt =
                        thread.evidenceId === undefined
                            ? doc
                                  .textBetween(thread.from, thread.to, " ")
                                  .trim()
                            : (evidence?.evidence.find(
                                  (item) => item.id === thread.evidenceId
                              )?.friendlyName ??
                              (thread.evidenceId
                                  ? `Evidence #${thread.evidenceId}`
                                  : "Evidence"));
                    const title =
                        thread.objectKind === "caption"
                            ? excerpt
                                ? `Caption: ${excerpt}`
                                : "Figure caption"
                            : excerpt;
                    const summary =
                        title.length > 120 ? `${title.slice(0, 117)}…` : title;
                    return (
                        <article
                            className="gw-comments-pane-thread"
                            key={thread.key}
                            onFocus={(event) => {
                                const button = event.target;
                                if (
                                    button instanceof HTMLButtonElement &&
                                    button.dataset.paneAction
                                ) {
                                    focusedAction.current = {
                                        button,
                                        thread,
                                        index,
                                        action: button.dataset.paneAction,
                                    };
                                }
                            }}
                            onBlur={(event) => {
                                if (event.relatedTarget)
                                    focusedAction.current = null;
                            }}
                            aria-current={thread === active || undefined}
                        >
                            <strong>{summary || "Commented text"}</strong>
                            <p>{first.comment}</p>
                            <small>
                                {first.author} · {thread.comments.length}{" "}
                                {thread.comments.length === 1
                                    ? "comment"
                                    : "comments"}
                                {thread.resolved && " · Resolved"}
                            </small>
                            <div className="gw-comments-pane-actions">
                                <button
                                    type="button"
                                    data-pane-action="jump"
                                    onClick={() => jump(thread)}
                                >
                                    Jump to comment
                                </button>
                                <button
                                    type="button"
                                    data-pane-action="open"
                                    onClick={() => onOpenThread(thread)}
                                    disabled={
                                        !!thread.objectKind &&
                                        !editor.isEditable
                                    }
                                >
                                    Open thread
                                </button>
                            </div>
                        </article>
                    );
                })}
            </div>
        </aside>
    );
}

function formatTimestamp(iso: string): string {
    try {
        return new Date(iso).toLocaleString();
    } catch {
        return iso;
    }
}

interface CommentCardProps {
    entry: CommentEntry;
    currentUser: string;
    onEdit: (updated: string) => void;
    onDelete: () => void;
}

function CommentCard({
    entry,
    currentUser,
    onEdit,
    onDelete,
}: CommentCardProps) {
    const [editing, setEditing] = useState(false);
    const [editText, setEditText] = useState(entry.comment);
    const isOwn = entry.author === currentUser;
    const fieldId = useId();

    return (
        <div
            className={`gw-comment-card ${isOwn ? "gw-comment-card-own" : ""}`}
        >
            <div className="gw-comment-card-header">
                <img
                    className="gw-comment-avatar"
                    src={`/users/${encodeURIComponent(entry.author)}/avatar`}
                    alt={`${entry.author} avatar`}
                    onError={(e) => {
                        (e.currentTarget as HTMLImageElement).style.display =
                            "none";
                    }}
                />
                <div className="gw-comment-meta">
                    <strong>{entry.author}</strong>
                    <small className="text-muted">
                        {formatTimestamp(entry.timestamp)}
                    </small>
                </div>
                {isOwn && !editing && (
                    <div className="gw-comment-actions">
                        <button
                            type="button"
                            className="btn btn-sm btn-outline-secondary"
                            onClick={() => {
                                setEditText(entry.comment);
                                setEditing(true);
                            }}
                        >
                            Edit
                        </button>
                        <button
                            type="button"
                            className="btn btn-sm btn-outline-danger"
                            onClick={onDelete}
                        >
                            Delete
                        </button>
                    </div>
                )}
            </div>
            {editing ? (
                <div className="gw-comment-edit-form">
                    <label htmlFor={fieldId} className="visually-hidden">
                        Edit comment
                    </label>
                    <textarea
                        id={fieldId}
                        className="form-control form-control-sm no-auto-rich-text"
                        rows={3}
                        value={editText}
                        autoFocus
                        onChange={(e) => setEditText(e.target.value)}
                    />
                    <div className="gw-comment-edit-buttons">
                        <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={!editText.trim()}
                            onClick={() => {
                                onEdit(editText.trim());
                                setEditing(false);
                            }}
                        >
                            Save
                        </button>
                        <button
                            type="button"
                            className="btn btn-sm btn-secondary"
                            onClick={() => setEditing(false)}
                        >
                            Cancel
                        </button>
                    </div>
                </div>
            ) : (
                <p className="gw-comment-text">{entry.comment}</p>
            )}
        </div>
    );
}

export function ObjectCommentButton({
    editor,
    node,
    getPos,
    editable,
}: ObjectCommentControlProps) {
    const kind = commentableObject(node);
    const commentCount = readObjectComments(node).length;
    const status = !commentCount
        ? "empty"
        : node.attrs.commentsResolved
          ? "resolved"
          : "open";
    const label =
        status === "empty"
            ? `Add ${kind} comment`
            : status === "resolved"
              ? `View resolved ${kind} comments (${commentCount})`
              : `View ${kind} comments (${commentCount})`;
    return (
        <button
            type="button"
            disabled={!editable}
            className="btn btn-sm gw-evidence-comment-button"
            aria-label={label}
            title={label}
            data-comment-status={status}
            onClick={(event) => {
                event.stopPropagation();
                const position = getPos();
                if (position === undefined) return;
                editor.view.dom.dispatchEvent(
                    new CustomEvent("gwopen-object-comment", {
                        detail: position,
                    })
                );
            }}
        >
            <FontAwesomeIcon icon={faComment} aria-hidden="true" />
            {commentCount > 0 && (
                <span className="gw-evidence-comment-count" aria-hidden="true">
                    {commentCount > 99 ? "99+" : commentCount}
                </span>
            )}
        </button>
    );
}

function selectedObject(editor: Editor) {
    const selection = editor.state.selection;
    return selection instanceof NodeSelection &&
        commentableObject(selection.node)
        ? selection
        : null;
}

export default function CommentButton({
    editor,
    paneTarget,
}: {
    editor: Editor;
    paneTarget?: HTMLElement | null;
}) {
    const [paneOpen, setPaneOpen] = useState(false);
    const [reveal, setReveal] = useState<{
        from: number;
        entry: string;
    } | null>(null);
    const [showResolved, setShowResolved] = useState(false);
    const paneId = useId();
    const paneToggle = useRef<HTMLButtonElement>(null);
    useEffect(() => {
        const button = paneToggle.current;
        // Django loads the Bootstrap bundle before the collaborative editor.
        const bootstrap = (
            window as Window & {
                bootstrap?: {
                    Tooltip: new (
                        element: HTMLElement,
                        options: {
                            title: string;
                            container: HTMLElement;
                            delay: { show: number; hide: number };
                            animation: boolean;
                        }
                    ) => { dispose: () => void };
                };
            }
        ).bootstrap;
        if (!button || !bootstrap) return;
        const tooltip = new bootstrap.Tooltip(button, {
            title: paneOpen
                ? "Hide the comments pane"
                : "Show/hide comment threads on the side",
            container: document.body,
            delay: { show: 75, hide: 0 },
            animation: false,
        });
        return () => tooltip.dispose();
    }, [paneOpen, paneTarget]);
    const [modalOpen, setModalOpen] = useState(false);
    const [comments, setComments] = useState<CommentEntry[]>([]);
    const [resolved, setResolved] = useState(false);
    const [newComment, setNewComment] = useState("");
    const [threadError, setThreadError] = useState("");
    const newCommentId = useId();
    const titleId = useId();

    const [existingThread, setExistingThread] = useState(false);
    const [objectKind, setObjectKind] = useState<CommentableObject | null>(
        null
    );

    const openedComments = useRef<CommentEntry[]>([]);
    // Map the target through document changes while the modal is open.
    const savedRange = useRef<{ from: number; to: number } | null>(null);
    const savedObject = useRef<string | null>(null);
    const openObject = useCallback(
        (position: number) => {
            if (!editor.isEditable) return;
            const node = editor.state.doc.nodeAt(position);
            if (!node) return;
            const kind = commentableObject(node);
            if (!kind) return;
            let anchor = node.attrs.insertionId as string | null;
            // Older objects and duplicate IDs acquire their own anchor on demand.
            if (!anchor || !findObjectInsertion(editor.state.doc, anchor)) {
                anchor = createObjectInsertionId();
                editor.view.dispatch(
                    editor.state.tr.setNodeAttribute(
                        position,
                        "insertionId",
                        anchor
                    )
                );
            }
            savedObject.current = anchor;
            if (paneOpen) editor.commands.setNodeSelection(position);
            const thread = readObjectComments(node);
            openedComments.current = thread;
            setComments(thread);
            setExistingThread(thread.length > 0);
            setResolved(thread.length > 0 && node.attrs.commentsResolved);
            setNewComment("");
            setThreadError("");
            setObjectKind(kind);
            setModalOpen(true);
        },
        [editor, paneOpen]
    );

    useEffect(() => {
        if (objectKind || !modalOpen) {
            savedRange.current = null;
            return;
        }
        const onTransaction = ({
            transaction,
        }: {
            transaction: import("@tiptap/pm/state").Transaction;
        }) => {
            savedRange.current = mapCommentRange(
                savedRange.current,
                transaction.mapping
            );
        };
        editor.on("transaction", onTransaction);
        return () => {
            editor.off("transaction", onTransaction);
        };
    }, [editor, objectKind, modalOpen]);

    useEffect(() => {
        return bindEditorView(editor, (view) => {
            function handleObject(event: Event) {
                if (
                    event instanceof CustomEvent &&
                    Number.isInteger(event.detail) &&
                    event.detail >= 0 &&
                    event.detail < editor.state.doc.content.size
                ) {
                    const node = editor.state.doc.nodeAt(event.detail);
                    const [entry] =
                        node && commentableObject(node)
                            ? readObjectComments(node)
                            : [];
                    if (paneOpen && node && entry) {
                        if (node.attrs.commentsResolved) setShowResolved(true);
                        editor.commands.setNodeSelection(event.detail);
                        setReveal({
                            from: event.detail,
                            entry: commentKey(entry),
                        });
                    } else openObject(event.detail);
                }
            }

            function handleClick(e: MouseEvent) {
                const target = e.target;
                if (!(target instanceof Element)) return;
                const mark = target.closest(".gw-comment");
                if (!mark) return;
                if (paneOpen) {
                    const keys = new Set(
                        parseComments(
                            mark.getAttribute("data-gw-comments")
                        ).map(commentKey)
                    );
                    const pos = view.posAtDOM(mark, 0);
                    const targetThread = collectTextThreads(
                        editor.state.doc,
                        editor.schema.marks.gwComment
                    ).find(
                        (thread) =>
                            thread.from <= pos &&
                            pos < thread.to &&
                            matchingCommentMarks(
                                thread.marks,
                                editor.schema.marks.gwComment,
                                keys
                            ).length
                    );
                    if (!targetThread) return;
                    const thread = readThread(targetThread.marks);
                    if (thread.resolved) setShowResolved(true);
                    editor.commands.setTextSelection({
                        from: targetThread.from,
                        to: targetThread.to,
                    });
                    setReveal({
                        from: targetThread.from,
                        entry: commentKey(thread.comments[0]),
                    });
                    return;
                }
                const position = view.posAtCoords({
                    left: e.clientX,
                    top: e.clientY,
                });
                if (!position) return;
                // Explicitly preserve the clicked position when focusing an unfocused editor.
                requestAnimationFrame(() => {
                    if (view.isDestroyed) return;
                    editor.chain().focus().setTextSelection(position.pos).run();
                    if (!editor.isActive("gwComment")) return;
                    editor.chain().extendMarkRange("gwComment").run();
                    const { from, to } = editor.state.selection;
                    savedRange.current = { from, to };
                    const thread = readSelectedThread(editor);
                    openedComments.current = thread.comments;
                    setComments(thread.comments);
                    setResolved(thread.resolved);
                    setNewComment("");
                    setExistingThread(true);
                    setObjectKind(null);
                    setThreadError("");
                    setModalOpen(true);
                });
            }
            const { dom } = view;
            dom.addEventListener("click", handleClick);
            dom.addEventListener("gwopen-object-comment", handleObject);
            return () => {
                dom.removeEventListener("click", handleClick);
                dom.removeEventListener("gwopen-object-comment", handleObject);
            };
        });
    }, [editor, openObject, paneOpen]);

    const textControls = useEditorState({
        editor,
        selector: ({ editor }) => {
            if (!editor?.isInitialized)
                return { enabled: false, active: false };
            const object = selectedObject(editor);
            if (object)
                return {
                    enabled: editor.isEditable,
                    active: readObjectComments(object.node).length > 0,
                };
            const active = editor.isActive("gwComment");
            return {
                enabled: active || !editor.state.selection.empty,
                active,
            };
        },
    });

    function applyComment(action: "save" | "toggle" | "remove"): boolean {
        const original = new Map(
            openedComments.current.map((entry) => [commentKey(entry), entry])
        );
        const draft = new Map(
            comments.map((entry) => [commentKey(entry), entry])
        );
        const entryKeys = new Set(original.keys());

        function refreshBeforeRemoving(
            live: CommentEntry[],
            liveResolved: boolean
        ) {
            if (
                action !== "remove" ||
                !live.some((entry) => !entryKeys.has(commentKey(entry)))
            ) {
                return false;
            }
            openedComments.current = live;
            setComments(
                live.flatMap((entry) => {
                    const before = original.get(commentKey(entry));
                    if (!before) return [entry];
                    const edited = draft.get(commentKey(entry));
                    return edited
                        ? [edited.comment === before.comment ? entry : edited]
                        : [];
                })
            );
            setResolved(liveResolved);
            setThreadError(
                "New replies arrived. Review them before choosing Remove All again."
            );
            return true;
        }

        const reply =
            action !== "remove" && newComment.trim()
                ? {
                      author: getCurrentUsername(),
                      comment: newComment.trim(),
                      timestamp: new Date().toISOString(),
                  }
                : null;
        if (objectKind) {
            if (!editor.isEditable) {
                setThreadError(
                    "Editing is unavailable while collaboration is disconnected."
                );
                return false;
            }
            const target = savedObject.current
                ? findObjectInsertion(editor.state.doc, savedObject.current)
                : undefined;
            if (!target) {
                setThreadError(
                    `This ${objectKind} insertion is no longer available.`
                );
                return false;
            }
            const live = readObjectComments(target.node);
            if (
                existingThread &&
                !live.some((entry) => entryKeys.has(commentKey(entry)))
            ) {
                setThreadError(
                    "This comment thread was removed or could no longer be identified. Your draft is still here."
                );
                return false;
            }
            if (refreshBeforeRemoving(live, target.node.attrs.commentsResolved))
                return false;
            return updateObjectThread(
                editor,
                target,
                openedComments.current,
                comments,
                reply,
                action,
                resolved
            );
        }
        let range = savedRange.current;
        const { doc, schema, tr } = editor.state;
        const markType = schema.marks.gwComment;
        let entries: CommentEntry[] = [];
        let currentResolved = false;
        let liveMarks: Mark[] = [];

        if (existingThread) {
            // Yjs can replace the entire editor document in a single transaction.
            // Find the same thread by its entries when position mapping loses the range.
            const threads = collectTextThreads(doc, markType).filter(
                ({ marks }) =>
                    matchingCommentMarks(marks, markType, entryKeys).length > 0
            );
            const mappedRange = range;
            const mappedThreads = threads.filter(
                (thread) =>
                    mappedRange &&
                    thread.from < mappedRange.to &&
                    mappedRange.from < thread.to
            );
            const candidates = mappedThreads.length ? mappedThreads : threads;
            // A removed or ambiguous thread must not be rewritten.
            if (candidates.length !== 1) {
                setThreadError(
                    "This comment thread was removed or could no longer be identified. Your draft is still here."
                );
                return false;
            }
            const [current] = candidates;
            range = current;
            liveMarks = current.marks;
            const live = readThread(liveMarks);
            if (refreshBeforeRemoving(live.comments, live.resolved))
                return false;
            currentResolved = live.resolved;
            // Apply local edits and deletions to the live thread, preserving incoming replies.
            for (const entry of live.comments) {
                const key = commentKey(entry);
                const before = original.get(key);
                const after = draft.get(key);
                if (!before) entries.push(entry);
                else if (after)
                    entries.push(
                        after.comment === before.comment ? entry : after
                    );
            }
        }

        if (action === "remove") {
            entries = [];
        } else if (reply) {
            entries.push(reply);
        }

        if (!range) {
            setThreadError(
                "The selected text is no longer available. Your draft is still here."
            );
            return false;
        }
        const { from, to } = range;
        for (const mark of liveMarks) {
            tr.removeMark(from, to, mark);
        }
        if (entries.length > 0) {
            tr.addMark(
                from,
                to,
                markType.create({
                    comments: entries,
                    resolved: action === "toggle" ? !resolved : currentResolved,
                })
            );
        }
        editor.view.dispatch(tr);
        return true;
    }

    function openModal() {
        const object = selectedObject(editor);
        if (object) {
            openObject(object.from);
            return;
        }
        setObjectKind(null);
        setThreadError("");
        setExistingThread(editor.isActive("gwComment"));
        if (editor.isActive("gwComment")) {
            editor.chain().focus().extendMarkRange("gwComment").run();
            const { from, to } = editor.state.selection;
            savedRange.current = { from, to };
            const thread = readSelectedThread(editor);
            openedComments.current = thread.comments;
            setComments(thread.comments);
            setResolved(thread.resolved);
        } else {
            const { from, to } = editor.state.selection;
            savedRange.current = { from, to };
            setComments([]);
            setResolved(false);
        }
        setNewComment("");
        setModalOpen(true);
    }

    function openPaneThread(thread: PaneThread) {
        if (thread.objectKind) {
            openObject(thread.from);
            return;
        }
        editor.commands.setTextSelection({ from: thread.from, to: thread.to });
        savedRange.current = { from: thread.from, to: thread.to };
        openedComments.current = thread.comments;
        setComments(thread.comments);
        setResolved(thread.resolved);
        setExistingThread(true);
        setObjectKind(null);
        setNewComment("");
        setThreadError("");
        setModalOpen(true);
    }

    function handleSave() {
        if (applyComment("save")) setModalOpen(false);
    }

    function handleResolveToggle() {
        if (applyComment("toggle")) setModalOpen(false);
    }

    function handleRemoveAll() {
        if (applyComment("remove")) setModalOpen(false);
    }

    function handleEditComment(index: number, updatedText: string) {
        setComments((prev) =>
            prev.map((c, i) =>
                i === index
                    ? {
                          ...c,
                          comment: updatedText,
                      }
                    : c
            )
        );
    }

    function handleDeleteComment(index: number) {
        setComments((prev) => prev.filter((_, i) => i !== index));
    }

    const currentUser = getCurrentUsername();
    const hasExistingComments = comments.length > 0;

    return (
        <>
            <button
                tabIndex={-1}
                title="Comment"
                type="button"
                disabled={!textControls.enabled}
                className={textControls.active ? "is-active" : undefined}
                onClick={(e) => {
                    e.preventDefault();
                    openModal();
                }}
            >
                <FontAwesomeIcon icon={faComment} aria-hidden="true" />
            </button>
            {paneTarget && (
                <button
                    ref={paneToggle}
                    type="button"
                    aria-expanded={paneOpen}
                    aria-controls={paneOpen ? paneId : undefined}
                    className="gw-comments-pane-toggle"
                    onClick={() => setPaneOpen(!paneOpen)}
                >
                    Comments
                </button>
            )}
            {paneTarget &&
                paneOpen &&
                createPortal(
                    <CommentsPane
                        editor={editor}
                        id={paneId}
                        showResolved={showResolved}
                        onShowResolved={setShowResolved}
                        onClose={() => {
                            setPaneOpen(false);
                            paneToggle.current?.focus();
                        }}
                        onOpenThread={openPaneThread}
                        reveal={reveal}
                        toggleRef={paneToggle}
                    />,
                    paneTarget
                )}
            <ReactModal
                isOpen={modalOpen}
                onRequestClose={() => setModalOpen(false)}
                contentLabel="Comments"
                aria={{ labelledby: titleId }}
                className="modal-dialog modal-dialog-centered gw-editor-dialog gw-comment-dialog"
            >
                <div className="modal-content gw-editor-dialog-content">
                    <div className="modal-header gw-editor-dialog-header">
                        <div>
                            <h5 id={titleId} className="modal-title">
                                {existingThread ? "Comments" : "Add Comment"}
                            </h5>
                            <p className="gw-editor-dialog-intro">
                                {objectKind
                                    ? `Review and discuss this ${objectKind} insertion.`
                                    : "Review and discuss the selected text."}
                            </p>
                            {resolved && (
                                <span className="badge bg-success">
                                    Resolved
                                </span>
                            )}
                        </div>
                        <button
                            type="button"
                            className="gw-editor-dialog-close"
                            aria-label="Close comment dialog"
                            onClick={() => setModalOpen(false)}
                        >
                            <FontAwesomeIcon
                                icon={faXmark}
                                aria-hidden="true"
                            />
                        </button>
                    </div>
                    <form
                        className="gw-editor-dialog-form"
                        onSubmit={(event) => {
                            event.preventDefault();
                            handleSave();
                        }}
                    >
                        <div className="modal-body gw-editor-dialog-body">
                            {threadError && (
                                <p className="alert alert-warning" role="alert">
                                    {threadError}
                                </p>
                            )}
                            {hasExistingComments && (
                                <div className="gw-comment-list mb-3">
                                    {comments.map((entry, i) => (
                                        <CommentCard
                                            key={commentKey(entry)}
                                            entry={entry}
                                            currentUser={currentUser}
                                            onEdit={(text) =>
                                                handleEditComment(i, text)
                                            }
                                            onDelete={() =>
                                                handleDeleteComment(i)
                                            }
                                        />
                                    ))}
                                </div>
                            )}
                            <div className="gw-editor-dialog-field">
                                <label htmlFor={newCommentId}>
                                    {hasExistingComments
                                        ? "Add a reply"
                                        : "Comment"}
                                </label>
                                <textarea
                                    id={newCommentId}
                                    className="form-control no-auto-rich-text"
                                    rows={4}
                                    value={newComment}
                                    autoFocus={!hasExistingComments}
                                    placeholder={
                                        hasExistingComments
                                            ? "Write a reply..."
                                            : "Write a comment..."
                                    }
                                    onChange={(event) =>
                                        setNewComment(event.target.value)
                                    }
                                />
                            </div>
                        </div>
                        <div className="modal-footer gw-editor-dialog-footer flex-wrap gap-2">
                            {hasExistingComments && (
                                <>
                                    <button
                                        type="button"
                                        className="btn btn-outline-danger me-auto"
                                        onClick={handleRemoveAll}
                                    >
                                        Remove All
                                    </button>
                                    <button
                                        type="button"
                                        className="btn btn-outline-secondary"
                                        onClick={handleResolveToggle}
                                    >
                                        {resolved ? "Unresolve" : "Resolve"}
                                    </button>
                                </>
                            )}
                            <button
                                type="button"
                                className="btn btn-outline-secondary"
                                onClick={() => setModalOpen(false)}
                            >
                                Cancel
                            </button>
                            <button
                                type="submit"
                                className="btn gw-editor-primary-action"
                                disabled={
                                    !existingThread &&
                                    !newComment.trim() &&
                                    comments.length === 0
                                }
                            >
                                Save
                            </button>
                        </div>
                    </form>
                </div>
            </ReactModal>
        </>
    );
}
