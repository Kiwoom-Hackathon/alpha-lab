import { useRef, useEffect } from "react";
import * as monaco from "monaco-editor/editor/editor.api";
import Worker from "monaco-editor/editor/editor.worker?worker";
Object.assign(self, { MonacoEnvironment: { getWorker: () => new Worker() } });
export default function Editor({
  value,
  change,
}: {
  value: string;
  change: (s: string) => void;
}) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const editor = monaco.editor.create(el.current!, {
      value,
      theme: "vs-dark",
      language: "plaintext",
      automaticLayout: true,
      wordWrap: "on",
      minimap: { enabled: false },
      lineNumbers: "off",
      folding: false,
      scrollBeyondLastLine: false,
      fontSize: 14,
      padding: { top: 14 },
    });
    editor.onDidChangeModelContent(() => change(editor.getValue()));
    return () => editor.dispose();
  }, []);
  return <div ref={el} style={{ height: 110 }} />;
}
