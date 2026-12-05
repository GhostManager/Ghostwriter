import type { Editor } from "@tiptap/core";
import type { EditorView } from "@tiptap/pm/view";

export function bindEditorView(
    editor: Editor,
    bind: (view: EditorView) => () => void
) {
    let unbind: (() => void) | undefined;
    const onUnmount = () => {
        unbind?.();
        unbind = undefined;
    };
    const onMount = () => {
        onUnmount();
        if (!editor.isDestroyed) unbind = bind(editor.view);
    };

    editor.on("mount", onMount);
    editor.on("unmount", onUnmount);
    onMount();
    return () => {
        editor.off("mount", onMount);
        editor.off("unmount", onUnmount);
        onUnmount();
    };
}
