import { Editor } from "@tiptap/core";
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import CommentButton from "../../../src/frontend/collab_forms/rich_text_editor/comment";
import EvidenceButton from "../../../src/frontend/collab_forms/rich_text_editor/evidence";
import { createGhostwriterExtensions } from "../../../src/tiptap_gw";

declare global {
    interface Window {
        deferredEditorControl?: "comment" | "evidence";
    }
}

function DeferredEditorView({ content }: { content: string }) {
    const container = useRef<HTMLDivElement>(null);
    const [editor] = useState(
        () =>
            new Editor({
                content,
                element: null,
                extensions: createGhostwriterExtensions(),
            })
    );

    useEffect(() => {
        // The toolbar commits before its editor has a ProseMirror view.
        editor.mount(container.current!);
        return () => editor.destroy();
    }, [editor]);

    return (
        <>
            {window.deferredEditorControl === "evidence" ? (
                <EvidenceButton editor={editor} />
            ) : (
                <CommentButton editor={editor} />
            )}
            <div ref={container} />
        </>
    );
}

const source = document.querySelector("textarea")!;
const target = document.createElement("div");
source.replaceWith(target);
createRoot(target).render(<DeferredEditorView content={source.value} />);
