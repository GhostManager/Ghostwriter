import Collaboration from "@tiptap/extension-collaboration";
import { useEditor } from "@tiptap/react";
import { createRoot } from "react-dom/client";
import * as Y from "yjs";
import { CollaborativeEditorSurface } from "../../../src/frontend/collab_forms/rich_text_editor";
import { createGhostwriterExtensions } from "../../../src/tiptap_gw";
import { EvidencesContext } from "../../../src/tiptap_gw/evidence";

const sharedDocument = new Y.Doc();
const extensions = [
    ...createGhostwriterExtensions({ undoRedo: false }),
    Collaboration.configure({ document: sharedDocument }),
];

// The test controls when each user receives the other user's Yjs updates.
declare global {
    interface Window {
        commentTestSync: {
            readUpdate: () => number[];
            applyUpdate: (update: number[]) => void;
        };
    }
}

window.commentTestSync = {
    readUpdate: () => Array.from(Y.encodeStateAsUpdate(sharedDocument)),
    applyUpdate: (update) =>
        Y.applyUpdate(sharedDocument, Uint8Array.from(update)),
};

function CollaborativeEditor({ content }: { content?: string }) {
    const editor = useEditor({
        extensions,
        onCreate: ({ editor }) => {
            if (content) editor.commands.setContent(content);
        },
    });

    return (
        <div className="collab-editor">
            <EvidencesContext.Provider
                value={{
                    evidence: [
                        {
                            id: 42,
                            friendlyName: "Example evidence",
                            caption: "Example caption",
                            document: "example.pdf",
                        },
                        {
                            id: 43,
                            friendlyName: "Example text evidence",
                            caption: "Example transcript",
                            document: "example.txt",
                        },
                    ],
                    uploadUrl: "",
                    poll: async () => {},
                }}
            >
                <CollaborativeEditorSurface editor={editor} editable />
            </EvidencesContext.Provider>
        </div>
    );
}

const target = document.createElement("div");
const source = document.querySelector("textarea");
source?.replaceWith(target);
createRoot(target).render(<CollaborativeEditor content={source?.value} />);
