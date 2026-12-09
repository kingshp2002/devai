import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, post } from "../api";
import type { FileView, SearchHit, TreeEntry, TreePage } from "../types";
import { Badge, Card, ErrorNote, Empty } from "./ui";

const FILE_PAGE = 400;

function parentPath(path: string): string {
  const parts = path.split("/").filter(Boolean);
  parts.pop();
  return parts.join("/");
}

export default function Explorer(props: {
  projectRoot: string;
  onProjectChanged: () => void;
}) {
  const [treePath, setTreePath] = useState("");
  const [tree, setTree] = useState<TreePage | null>(null);
  const [file, setFile] = useState<FileView | null>(null);
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [projects, setProjects] = useState<{ path: string; name: string; current: boolean }[]>([]);
  const [pathInput, setPathInput] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const loadProjects = useCallback(async () => {
    try {
      const result = await api<{ projects: typeof projects; current: string }>("/api/projects");
      setProjects(result.projects);
    } catch {
      /* non critical */
    }
  }, []);

  const loadTree = useCallback(async (path: string) => {
    setBusy(true);
    try {
      const page = await api<TreePage>(`/api/tree?path=${encodeURIComponent(path)}`);
      setTree(page);
      setTreePath(page.path);
      setError("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "cannot list directory");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void loadProjects();
    void loadTree("");
  }, [loadProjects, loadTree]);

  useEffect(() => {
    if (props.projectRoot) setPathInput(props.projectRoot);
  }, [props.projectRoot]);

  const openFile = async (path: string, start = 1, mode: "replace" | "append" = "replace") => {
    setBusy(true);
    try {
      const view = await api<FileView>(
        `/api/file?path=${encodeURIComponent(path)}&start=${start}&end=${start + FILE_PAGE - 1}`,
      );
      setFile(mode === "append" && file ? { ...view, content: `${file.content}\n${view.content}` } : view);
      setError("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "cannot read file");
    } finally {
      setBusy(false);
    }
  };

  const runSearch = async (event: FormEvent) => {
    event.preventDefault();
    if (!query.trim()) return;
    setBusy(true);
    try {
      const result = await api<{ matches: SearchHit[] }>(
        `/api/search?q=${encodeURIComponent(query.trim())}`,
      );
      setHits(result.matches);
      setError("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "search failed");
    } finally {
      setBusy(false);
    }
  };

  const switchProject = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await post("/api/project", { path: pathInput.trim() });
      setFile(null);
      setHits(null);
      await loadProjects();
      await loadTree("");
      props.onProjectChanged();
      setError("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "cannot select that directory");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="explorer">
      <div className="column">
        <Card title="Project">
          <form className="inline-form" onSubmit={switchProject}>
            <input
              value={pathInput}
              onChange={(event) => setPathInput(event.target.value)}
              placeholder="/absolute/path/to/project"
              spellCheck={false}
            />
            <button className="primary" type="submit" disabled={busy || !pathInput.trim()}>
              select
            </button>
          </form>
          <p className="hint">Only absolute local directories. Access stays inside the selected folder.</p>
          <div className="project-list">
            {projects.map((project) => (
              <button
                key={project.path}
                className={`project-row ${project.current ? "current" : ""}`}
                onClick={() => setPathInput(project.path)}
                title={project.path}
              >
                <span>{project.name}</span>
                {project.current && <Badge tone="gold">current</Badge>}
              </button>
            ))}
          </div>
        </Card>

        <Card
          title="Files"
          actions={
            <button
              className="ghost-button"
              onClick={() => void loadTree(treePath ? parentPath(treePath) : "")}
              disabled={!treePath || busy}
            >
              up
            </button>
          }
        >
          <ErrorNote message={error} onDismiss={() => setError("")} />
          <div className="tree-path">
            <code>/{treePath}</code>
            {tree && <span className="muted">{tree.total} entries</span>}
          </div>
          {tree && tree.entries.length === 0 && <Empty>Empty directory.</Empty>}
          <ul className="tree">
            {tree?.entries.map((entry: TreeEntry) => (
              <li key={entry.path}>
                <button
                  className={`tree-row ${entry.dir ? "dir" : ""}`}
                  onClick={() => (entry.dir ? void loadTree(entry.path) : void openFile(entry.path))}
                  title={entry.path}
                >
                  <span className="tree-icon">{entry.dir ? "▸" : "·"}</span>
                  <span className="truncate">{entry.name}</span>
                  {!entry.dir && <span className="muted tree-size">{entry.size} B</span>}
                </button>
              </li>
            ))}
          </ul>
        </Card>

        <Card title="Search">
          <form className="inline-form" onSubmit={runSearch}>
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="search code…"
              spellCheck={false}
            />
            <button className="ghost-button" type="submit" disabled={busy || !query.trim()}>
              find
            </button>
          </form>
          {hits === null ? (
            <p className="hint">Uses the existing code_search tool (respects .gitignore).</p>
          ) : hits.length === 0 ? (
            <Empty>No matches.</Empty>
          ) : (
            <ul className="hits">
              {hits.map((hit, index) => (
                <li key={`${hit.path}:${hit.line}:${index}`}>
                  <button onClick={() => void openFile(hit.path)}>
                    <code>
                      {hit.path}:{hit.line}
                    </code>
                    <span className="hit-text">{hit.text}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <div className="column">
        <Card
          title={file ? file.path : "File"}
          actions={
            file && (
              <span className="muted">
                lines {file.start}–{file.end} of {file.lines}
              </span>
            )
          }
        >
          {!file ? (
            <Empty>Select a file to read it. Large files are paged, never loaded whole.</Empty>
          ) : (
            <>
              <pre className="code">
                {file.content.split("\n").map((line, index) => (
                  <div key={index} className="code-line">
                    <span className="code-num">{file.start + index}</span>
                    <span>{line || " "}</span>
                  </div>
                ))}
              </pre>
              <div className="row-actions">
                {file.start > 1 && (
                  <button
                    className="ghost-button"
                    onClick={() => void openFile(file.path, Math.max(1, file.start - FILE_PAGE))}
                  >
                    previous page
                  </button>
                )}
                {file.truncated && (
                  <button
                    className="ghost-button"
                    onClick={() => void openFile(file.path, file.end + 1, "append")}
                  >
                    load next {FILE_PAGE} lines
                  </button>
                )}
              </div>
            </>
          )}
        </Card>
      </div>
    </div>
  );
}
