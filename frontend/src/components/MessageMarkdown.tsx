import rehypeHighlight from "rehype-highlight";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import ReactMarkdown from "react-markdown";

import styles from "./MessageMarkdown.module.css";

export function MessageMarkdown({ content }: { content: string }) {
  return (
    <div className={styles.markdown}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize, rehypeHighlight]}
        skipHtml
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
