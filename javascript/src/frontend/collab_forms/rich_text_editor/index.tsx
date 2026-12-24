import "../editor.scss";

import { ChainedCommands, Editor } from "@tiptap/core";
import {
    EditorContent,
    EditorContext,
    useEditor,
    useEditorState,
} from "@tiptap/react";
import { faAlignCenter } from "@fortawesome/free-solid-svg-icons/faAlignCenter";
import { faBold } from "@fortawesome/free-solid-svg-icons/faBold";
import { faChevronDown } from "@fortawesome/free-solid-svg-icons/faChevronDown";
import { faChevronRight } from "@fortawesome/free-solid-svg-icons/faChevronRight";
import { faCode } from "@fortawesome/free-solid-svg-icons/faCode";
import { faHeading } from "@fortawesome/free-solid-svg-icons/faHeading";
import { faItalic } from "@fortawesome/free-solid-svg-icons/faItalic";
import { faList } from "@fortawesome/free-solid-svg-icons/faList";
import { faHighlighter, faQuoteLeft } from "@fortawesome/free-solid-svg-icons";
import { faSubscript } from "@fortawesome/free-solid-svg-icons/faSubscript";
import { faSuperscript } from "@fortawesome/free-solid-svg-icons/faSuperscript";
import { faTable } from "@fortawesome/free-solid-svg-icons/faTable";
import { faTerminal } from "@fortawesome/free-solid-svg-icons/faTerminal";
import { faTextSlash } from "@fortawesome/free-solid-svg-icons/faTextSlash";
import { faUnderline } from "@fortawesome/free-solid-svg-icons/faUnderline";
import { faBars } from "@fortawesome/free-solid-svg-icons/faBars";
import { faRotateLeft } from "@fortawesome/free-solid-svg-icons/faRotateLeft";
import { faRotateRight } from "@fortawesome/free-solid-svg-icons/faRotateRight";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { HocuspocusProvider } from "@hocuspocus/provider";
import {
    Menu,
    SubMenu,
    MenuButton,
    MenuItem,
    MenuDivider,
} from "@szhsin/react-menu";
import { useEffect, useMemo, useState } from "react";
import * as Y from "yjs";
import Collaboration from "@tiptap/extension-collaboration";
import CollaborationCaret from "@tiptap/extension-collaboration-caret";
import EXTENSIONS from "../../../tiptap_gw";
import { ObjectCommentControl } from "../../../tiptap_gw/evidence";
import LinkButton from "./link";
import CommentButton, { ObjectCommentButton } from "./comment";
import HeadingIdButton from "./heading";
import ColorButton from "./color";
import { TableCaptionBookmarkButton, TableCellBackgroundColor } from "./table";
import CaptionButton from "./caption";
import FootnoteButton from "./footnote";
import PassiveVoiceButton from "./passive_voice";

// For debugging
//(window as any).tiptapSchema = getSchema(EXTENSIONS);

function FormatButton(props: {
    editor: Editor;
    chain: (ch: ChainedCommands) => ChainedCommands;
    tooltip?: string;
    active?: boolean | string | {} | ((e: Editor) => boolean);
    enable?: boolean | null | ((e: Editor) => boolean);
    menuItem?: boolean;
    children: React.ReactNode;
}) {
    const editor = props.editor;
    const { enabled, active } = useEditorState({
        editor,
        selector: ({ editor }) => {
            if (!editor.isInitialized) return { enabled: false, active: false };

            let enabled = false;
            if (typeof props.enable === "function")
                enabled = props.enable(editor);
            else if (typeof props.enable === "boolean") enabled = props.enable;
            else enabled = props.chain(editor.can().chain().focus()).run();

            let active = false;
            if (props.active === undefined) active = false;
            else if (typeof props.active === "function")
                active = props.active(editor);
            else if (typeof props.active === "boolean") active = props.active;
            else active = editor.isActive(props.active);

            return { enabled, active };
        },
    });

    if (props.menuItem === true) {
        return (
            <MenuItem
                onClick={() => {
                    props.chain(editor.chain().focus()).run();
                }}
                disabled={!enabled}
                className={active ? "is-active" : undefined}
                title={props.tooltip}
            >
                {props.children}
            </MenuItem>
        );
    }
    return (
        <button
            type="button"
            onClick={(ev) => {
                ev.preventDefault();
                props.chain(editor.chain().focus()).run();
            }}
            disabled={!enabled}
            className={active ? "is-active" : undefined}
            tabIndex={-1}
            title={props.tooltip}
            aria-label={props.tooltip}
        >
            {props.children}
        </button>
    );
}

export function Toolbar(props: {
    editor: Editor | null;
    extra?: (editor: Editor) => React.ReactNode;
    history?: boolean;
    comments?: boolean;
    commentsPaneTarget?: HTMLElement | null;
    profile?: "compact" | "standard" | "narrative" | "full";
}) {
    const editor = props.editor;
    if (!editor || editor.isDestroyed) return null;

    if (props.profile === "compact") {
        return (
            <div className="control-group" aria-label="Text formatting">
                <div className="button-group">
                    <FormatButton
                        editor={editor}
                        chain={(c) => c.toggleBold()}
                        active="bold"
                        tooltip="Bold"
                    >
                        <FontAwesomeIcon icon={faBold} />
                    </FormatButton>
                    <FormatButton
                        editor={editor}
                        chain={(c) => c.toggleItalic()}
                        active="italic"
                        tooltip="Italic"
                    >
                        <FontAwesomeIcon icon={faItalic} />
                    </FormatButton>
                    <LinkButton editor={editor} />
                    <Menu
                        portal
                        menuClassName="collab-edit-toolbar-menu"
                        menuButton={
                            <MenuButton tabIndex={-1} title="List">
                                <FontAwesomeIcon icon={faList} />
                                <FontAwesomeIcon icon={faChevronDown} />
                            </MenuButton>
                        }
                    >
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.toggleBulletList()}
                            active="bulletList"
                        >
                            Bullet list
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.toggleOrderedList()}
                            active="orderedList"
                        >
                            Numbered list
                        </FormatButton>
                    </Menu>
                    <FormatButton
                        editor={editor}
                        chain={(c) => c.unsetAllMarks()}
                        tooltip="Clear formatting"
                    >
                        <FontAwesomeIcon icon={faTextSlash} />
                    </FormatButton>
                </div>
            </div>
        );
    }

    return (
        <div className="control-group" aria-label="Text formatting">
            {props.history && (
                <>
                    <div className="button-group">
                        <FormatButton
                            editor={editor}
                            chain={(c) => c.undo()}
                            tooltip="Undo"
                        >
                            <FontAwesomeIcon icon={faRotateLeft} />
                        </FormatButton>
                        <FormatButton
                            editor={editor}
                            chain={(c) => c.redo()}
                            tooltip="Redo"
                        >
                            <FontAwesomeIcon icon={faRotateRight} />
                        </FormatButton>
                    </div>
                    <div className="separator" />
                </>
            )}
            <div className="button-group">
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleBold()}
                    active="bold"
                    tooltip="Bold"
                >
                    <FontAwesomeIcon icon={faBold} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleItalic()}
                    active="italic"
                    tooltip="Italic"
                >
                    <FontAwesomeIcon icon={faItalic} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleUnderline()}
                    active="underline"
                    tooltip="Underline"
                >
                    <FontAwesomeIcon icon={faUnderline} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleCode()}
                    active="code"
                    tooltip="Code Segment"
                >
                    <FontAwesomeIcon icon={faCode} />
                </FormatButton>
                <LinkButton editor={editor} />
                {props.comments && (
                    <CommentButton
                        editor={editor}
                        paneTarget={props.commentsPaneTarget}
                    />
                )}
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleSubscript()}
                    active="sub"
                    tooltip="Subscript"
                >
                    <FontAwesomeIcon icon={faSubscript} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleSuperscript()}
                    active="sup"
                    tooltip="Superscript"
                >
                    <FontAwesomeIcon icon={faSuperscript} />
                </FormatButton>
                <ColorButton editor={editor} />
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleHighlight()}
                    active="highlight"
                    tooltip="Highlight"
                >
                    <FontAwesomeIcon icon={faHighlighter} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.unsetAllMarks()}
                    tooltip="Clear Formatting"
                >
                    <FontAwesomeIcon icon={faTextSlash} />
                </FormatButton>
            </div>
            <div className="separator" />
            <div className="button-group">
                <Menu
                    portal
                    menuClassName="collab-edit-toolbar-menu"
                    menuButton={
                        <MenuButton tabIndex={-1} title="Heading">
                            <FontAwesomeIcon icon={faHeading} />
                            <FontAwesomeIcon icon={faChevronDown} />
                        </MenuButton>
                    }
                >
                    {([1, 2, 3, 4, 5, 6] as const).map((level) => (
                        <FormatButton
                            key={level}
                            menuItem
                            editor={editor}
                            chain={(c) => c.toggleHeading({ level })}
                            active={(e) => e.isActive("gwheading", { level })}
                        >
                            Heading {level}
                        </FormatButton>
                    ))}

                    <HeadingIdButton editor={editor} />
                </Menu>
                <Menu
                    portal
                    menuClassName="collab-edit-toolbar-menu"
                    menuButton={
                        <MenuButton tabIndex={-1} title="Justification">
                            <FontAwesomeIcon icon={faAlignCenter} />
                            <FontAwesomeIcon icon={faChevronDown} />
                        </MenuButton>
                    }
                >
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.setTextAlign("left")}
                        active={{ textAlign: "left" }}
                        enable
                    >
                        Left
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.setTextAlign("center")}
                        active={{ textAlign: "center" }}
                        enable
                    >
                        Center
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.setTextAlign("right")}
                        active={{ textAlign: "right" }}
                        enable
                    >
                        Right
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.setTextAlign("justify")}
                        active={{ textAlign: "justify" }}
                        enable
                    >
                        Justify
                    </FormatButton>
                </Menu>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleCodeBlock()}
                    active="codeBlock"
                    tooltip="Code Block"
                >
                    <FontAwesomeIcon icon={faTerminal} />
                </FormatButton>
                <FormatButton
                    editor={editor}
                    chain={(c) => c.toggleBlockquote()}
                    active="blockquote"
                    tooltip="Blockquote"
                >
                    <FontAwesomeIcon icon={faQuoteLeft} />
                </FormatButton>
            </div>
            <div className="separator" />
            <div className="button-group">
                <Menu
                    portal
                    menuClassName="collab-edit-toolbar-menu"
                    menuButton={
                        <MenuButton tabIndex={-1} title="List">
                            <FontAwesomeIcon icon={faList} />
                            <FontAwesomeIcon icon={faChevronDown} />
                        </MenuButton>
                    }
                >
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.toggleBulletList()}
                        active="bulletList"
                    >
                        Bullet
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.toggleOrderedList()}
                        active="orderedList"
                    >
                        Ordered
                    </FormatButton>
                </Menu>
                <Menu
                    portal
                    menuClassName="collab-edit-toolbar-menu"
                    menuButton={
                        <MenuButton tabIndex={-1} title="Table">
                            <FontAwesomeIcon icon={faTable} />
                            <FontAwesomeIcon icon={faChevronDown} />
                        </MenuButton>
                    }
                >
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) =>
                            c.insertTable({
                                rows: 3,
                                cols: 3,
                                withHeaderRow: true,
                            })
                        }
                    >
                        Insert
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.deleteTable()}
                    >
                        Delete
                    </FormatButton>
                    <SubMenu
                        label={
                            <span>
                                Columns
                                <FontAwesomeIcon icon={faChevronRight} />
                            </span>
                        }
                    >
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.toggleHeaderColumn()}
                        >
                            Toggle header column
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.addColumnBefore()}
                        >
                            Add column before
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.addColumnAfter()}
                        >
                            Add column after
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.deleteColumn()}
                        >
                            Delete column
                        </FormatButton>
                    </SubMenu>
                    <SubMenu
                        label={
                            <span>
                                Rows
                                <FontAwesomeIcon icon={faChevronRight} />
                            </span>
                        }
                    >
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.toggleHeaderRow()}
                        >
                            Toggle header row
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.addRowBefore()}
                        >
                            Add row before
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.addRowAfter()}
                        >
                            Add row after
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.deleteRow()}
                        >
                            Delete row
                        </FormatButton>
                    </SubMenu>
                    <SubMenu
                        label={
                            <span>
                                Cells
                                <FontAwesomeIcon icon={faChevronRight} />
                            </span>
                        }
                    >
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.mergeCells()}
                        >
                            Merge cells
                        </FormatButton>
                        <FormatButton
                            menuItem
                            editor={editor}
                            chain={(c) => c.splitCell()}
                        >
                            Split cell
                        </FormatButton>
                        <TableCellBackgroundColor editor={editor} />
                    </SubMenu>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.addCaption()}
                    >
                        Add Caption
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.removeCaption()}
                    >
                        Remove Caption
                    </FormatButton>
                    <TableCaptionBookmarkButton editor={editor} />
                </Menu>
                <FormatButton editor={editor} chain={(c) => c.setPageBreak()}>
                    Page Break
                </FormatButton>
                <Menu
                    portal
                    menuClassName="collab-edit-toolbar-menu"
                    menuButton={
                        <MenuButton tabIndex={-1} title="Misc">
                            <FontAwesomeIcon icon={faBars} />
                        </MenuButton>
                    }
                >
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.changeCase("cycle")}
                    >
                        Cycle Text Case (Shift+F3)
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.changeCase("lower")}
                    >
                        Lowercase Text
                    </FormatButton>
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.changeCase("upper")}
                    >
                        Uppercase Text
                    </FormatButton>
                    <MenuDivider />
                    <CaptionButton editor={editor} />
                    <FootnoteButton editor={editor} />
                    <PassiveVoiceButton editor={editor} />
                    <FormatButton
                        menuItem
                        editor={editor}
                        chain={(c) => c.insertGwImage("CLIENT_LOGO")}
                    >
                        Insert Client Logo
                    </FormatButton>
                </Menu>
            </div>
            {props.extra && <div className="separator" />}
            {props.extra && props.extra(editor)}
        </div>
    );
}

export default function RichTextEditor(props: {
    connected: boolean;
    provider: HocuspocusProvider;
    fragment: Y.XmlFragment;
    toolbarExtra?: (editor: Editor) => React.ReactNode;
}) {
    const extensions = useMemo(
        () =>
            EXTENSIONS.concat(
                Collaboration.configure({
                    document: props.provider.document,
                    fragment: props.fragment,
                }),
                CollaborationCaret.configure({
                    provider: props.provider,
                    user: props.provider.awareness!.getLocalState()!.user,
                })
            ),
        [props.provider, props.fragment]
    );
    const editor = useEditor({
        extensions,
        // Create the editor after React commits the form.
        immediatelyRender: false,
    });

    useEffect(() => {
        editor?.setEditable(props.connected);
    }, [editor, props.connected]);

    return (
        <div
            className={
                "collab-editor " +
                (props.connected ? "" : "collab-editor-disabled")
            }
        >
            <CollaborativeEditorSurface
                editor={editor}
                editable={props.connected}
                toolbarExtra={props.toolbarExtra}
            />
        </div>
    );
}

export function CollaborativeEditorSurface({
    editor,
    editable,
    toolbarExtra,
}: {
    editor: Editor | null;
    editable: boolean;
    toolbarExtra?: (editor: Editor) => React.ReactNode;
}) {
    const [paneTarget, setPaneTarget] = useState<HTMLDivElement | null>(null);
    const objectComments = useMemo(
        () => ({ Control: ObjectCommentButton, editable }),
        [editable]
    );
    useEffect(() => {
        const workspace = paneTarget?.parentElement;
        const toolbar = workspace?.previousElementSibling;
        if (!workspace || !toolbar) return;
        const measureToolbar = () => {
            workspace.style.setProperty(
                "--gw-editor-toolbar-height",
                `${toolbar.getBoundingClientRect().height}px`
            );
        };
        measureToolbar();
        const observer = new ResizeObserver(measureToolbar);
        observer.observe(toolbar);
        return () => observer.disconnect();
    }, [editor, paneTarget]);
    return (
        <EditorContext.Provider value={{ editor }}>
            <Toolbar
                editor={editor}
                extra={toolbarExtra}
                comments
                commentsPaneTarget={paneTarget}
            />
            <div className="collab-editor-workspace">
                <div className="gw-comments-pane-slot" ref={setPaneTarget} />
                <ObjectCommentControl.Provider value={objectComments}>
                    <EditorContent
                        editor={editor}
                        className="collab-editor-content"
                    />
                </ObjectCommentControl.Provider>
            </div>
        </EditorContext.Provider>
    );
}
