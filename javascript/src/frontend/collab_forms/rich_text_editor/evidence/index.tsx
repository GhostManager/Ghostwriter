import { faPaperclip } from "@fortawesome/free-solid-svg-icons/faPaperclip";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { Editor } from "@tiptap/core";
import { useCallback, useContext, useEffect, useState } from "react";
import EvidenceModal from "./modal";
import { useEditorState } from "@tiptap/react";
import { EvidencesContext } from "../../../../tiptap_gw/evidence";
import { bindEditorView } from "../editor_view";

// null = closed, "new" = inserting, number = editing existing, { file } = paste-triggered upload
type ModalState = null | "new" | number | { file: File };

export default function EvidenceButton({ editor }: { editor: Editor }) {
    const [modalState, setModalState] = useState<ModalState>(null);
    const evidences = useContext(EvidencesContext);

    const { enabled, active } = useEditorState({
        editor,
        selector: ({ editor }) => {
            if (!editor.isInitialized) return { enabled: false, active: false };
            const enabled = editor
                .can()
                .chain()
                .focus()
                .setEvidence({ id: 1234 })
                .run();
            const active = editor.isActive("evidence");
            return { enabled, active };
        },
    });

    const applyCb = useCallback(
        (id: number | null) => {
            if (id) {
                editor.chain().setEvidence({ id }).run();
            }
            setModalState(null);
        },
        [setModalState, editor]
    );

    let modal = null;
    if (modalState !== null) {
        const initialId =
            typeof modalState === "number" ? modalState : null;
        const initialFile =
            typeof modalState === "object" ? modalState.file : undefined;
        modal = (
            <EvidenceModal
                editor={editor}
                initialId={initialId}
                initialFile={initialFile}
                setEvidenceId={applyCb}
            />
        );
    }

    useEffect(() => {
        return bindEditorView(editor, ({ dom }) => {
            const handleOpenModal = () => setModalState("new");
            const handlePaste = (ev: ClipboardEvent) => {
                const files = ev.clipboardData?.files;
                if (!files || files.length !== 1) return;
                const file = files[0];
                if (!file.type.match(/^image\/(png|jpeg)$/)) return;
                ev.preventDefault();
                setModalState({ file });
            };
            dom.addEventListener("openevidencemodal", handleOpenModal);
            // Capture phase so we intercept before ProseMirror's paste handler
            dom.addEventListener("paste", handlePaste, { capture: true });
            return () => {
                dom.removeEventListener("openevidencemodal", handleOpenModal);
                dom.removeEventListener("paste", handlePaste, {
                    capture: true,
                });
            };
        });
    }, [editor]);

    return (
        <>
            <button
                tabIndex={-1}
                title={"Evidence"}
                disabled={!enabled || !evidences}
                className={active ? "is-active" : undefined}
                onClick={(e) => {
                    e.preventDefault();
                    if (!evidences) return;
                    const active = editor.isActive("evidence");
                    if (active) {
                        setModalState(editor.getAttributes("evidence").id);
                    } else {
                        setModalState("new");
                    }
                }}
            >
                <FontAwesomeIcon icon={faPaperclip} />
            </button>
            {modal}
        </>
    );
}
