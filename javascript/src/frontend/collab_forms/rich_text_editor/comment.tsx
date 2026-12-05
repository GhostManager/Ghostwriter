import { faXmark } from "@fortawesome/free-solid-svg-icons/faXmark";
import { faComment } from "@fortawesome/free-solid-svg-icons/faComment";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { Editor } from "@tiptap/core";
import type { Mark, MarkType } from "@tiptap/pm/model";
import { useEditorState } from "@tiptap/react";
import { useEffect, useId, useRef, useState } from "react";
import ReactModal from "react-modal";
import { type CommentEntry } from "../../../tiptap_gw/comment";
import { mapCommentRange } from "../../../tiptap_gw/comment_range";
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

export default function CommentButton({ editor }: { editor: Editor }) {
    const [modalOpen, setModalOpen] = useState(false);
    const [comments, setComments] = useState<CommentEntry[]>([]);
    const [resolved, setResolved] = useState(false);
    const [newComment, setNewComment] = useState("");
    const newCommentId = useId();
    const titleId = useId();

    const [existingThread, setExistingThread] = useState(false);

    const openedComments = useRef<CommentEntry[]>([]);
    // Map the target through document changes while the modal is open.
    const savedRange = useRef<{ from: number; to: number } | null>(null);

    useEffect(() => {
        if (!modalOpen) {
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
    }, [editor, modalOpen]);

    // Open the modal when the user clicks directly on commented text
    useEffect(() => {
        return bindEditorView(editor, (view) => {
            function handleClick(e: MouseEvent) {
                const target = e.target;
                if (!(target instanceof Element)) return;
                if (!target.closest(".gw-comment")) return;
                const position = view.posAtCoords({
                    left: e.clientX,
                    top: e.clientY,
                });
                if (!position) return;
                // Explicitly preserve the clicked position when focusing an unfocused editor.
                requestAnimationFrame(() => {
                    if (view.isDestroyed) return;
                    editor
                        .chain()
                        .focus()
                        .setTextSelection(position.pos)
                        .run();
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
                    setModalOpen(true);
                });
            }
            const { dom } = view;
            dom.addEventListener("click", handleClick);
            return () => dom.removeEventListener("click", handleClick);
        });
    }, [editor]);

    const { enabled, active } = useEditorState({
        editor,
        selector: ({ editor }) => {
            if (!editor.isInitialized) return { enabled: false, active: false };
            const active = editor.isActive("gwComment");
            const { from, to } = editor.state.selection;
            return { enabled: active || from !== to, active };
        },
    });

    function applyComment(action: "save" | "toggle" | "remove") {
        let range = savedRange.current;
        const { doc, schema, tr } = editor.state;
        const markType = schema.marks.gwComment;
        let entries: CommentEntry[] = [];
        let currentResolved = false;
        let liveMarks: Mark[] = [];

        if (existingThread) {
            const original = new Map(
                openedComments.current.map((entry) => [
                    commentKey(entry),
                    entry,
                ])
            );
            const draft = new Map(
                comments.map((entry) => [commentKey(entry), entry])
            );
            const entryKeys = new Set(original.keys());
            const threads: { from: number; to: number; marks: Mark[] }[] = [];
            // Yjs can replace the entire editor document in a single transaction.
            // Find the same thread by its entries when position mapping loses the range.
            doc.descendants((node, pos) => {
                if (!node.isInline) return;
                const marks = matchingCommentMarks(
                    node.marks,
                    markType,
                    entryKeys
                );
                if (!marks.length) return;
                const previous = threads[threads.length - 1];
                if (
                    previous?.to === pos &&
                    previous.marks.length === marks.length &&
                    previous.marks.every((mark) => mark.isInSet(marks))
                ) {
                    previous.to += node.nodeSize;
                } else {
                    threads.push({ from: pos, to: pos + node.nodeSize, marks });
                }
            });
            const mappedRange = range;
            const mappedThreads = threads.filter(
                (thread) =>
                    mappedRange &&
                    thread.from < mappedRange.to &&
                    mappedRange.from < thread.to
            );
            const candidates = mappedThreads.length ? mappedThreads : threads;
            // A removed or ambiguous thread must not be rewritten.
            if (candidates.length !== 1) return;
            const [current] = candidates;
            range = current;
            liveMarks = current.marks;
            const live = readThread(liveMarks);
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
        } else if (newComment.trim()) {
            entries.push({
                author: getCurrentUsername(),
                comment: newComment.trim(),
                timestamp: new Date().toISOString(),
            });
        }

        if (!range) return;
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
    }

    function openModal() {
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

    function handleSave() {
        applyComment("save");
        setModalOpen(false);
    }

    function handleResolveToggle() {
        applyComment("toggle");
        setModalOpen(false);
    }

    function handleRemoveAll() {
        applyComment("remove");
        setModalOpen(false);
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
                disabled={!enabled}
                className={active ? "is-active" : undefined}
                onClick={(e) => {
                    e.preventDefault();
                    openModal();
                }}
            >
                <FontAwesomeIcon icon={faComment} />
            </button>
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
                                Review and discuss the selected text.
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
