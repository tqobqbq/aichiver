import { useState } from 'react';
import { Copy, Check } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';

export const CopyButton = ({ text }: { text: string }) => {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState(false);
  return <span className="conversation-copy">
    <button type="button" className="secondary small" aria-label={copied ? '已复制' : '复制内容'} onClick={async () => {
      try {
        await navigator.clipboard.writeText(text);
        setCopied(true);
        setError(false);
      } catch { setError(true); }
    }}>{copied ? <Check size={13} /> : <Copy size={13} />}{copied ? '已复制' : '复制'}</button>
    {error ? <span role="status">复制失败，请选择文本复制。</span> : null}
  </span>;
};

export const Markdown = ({ children }: { children: string }) => <div className="conversation-markdown">
  <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
    a: ({ children: label, href }) => <a href={href} target="_blank" rel="noreferrer">{label}</a>,
    img: ({ alt }) => <span className="muted">[图片：{alt || '未提供说明'}]</span>,
  }}>{children}</ReactMarkdown>
</div>;
