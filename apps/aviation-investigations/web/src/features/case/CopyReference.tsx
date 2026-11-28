import { useId, useState, type FocusEvent } from 'react';
import { Button } from '../../components/Button';
import { useCopyText } from '../../lib/use-copy-text';

/** What a page gives to copy: the reference text, or the reason it cannot be copied yet. */
export type ReferenceResult = { text: string } | { notReady: string };

export interface CopyReferenceProps {
  /** The button's label, such as "Copy reference". */
  label: string;
  /** Announced after a successful copy. */
  copiedMessage: string;
  /** Announced when the clipboard refuses the text, which is then shown to copy by hand. */
  failedMessage: string;
  /** Called on each click; a `notReady` result writes nothing and announces its reason. */
  reference: () => ReferenceResult;
}

/**
 * A copy action for case references (epic #14): the button, a polite status line and, after a
 * failed copy, the text in a read-only box to copy by hand. It knows no page; the page supplies
 * the wording and the text. Nothing of it prints.
 */
export function CopyReference({ label, copiedMessage, failedMessage, reference }: CopyReferenceProps) {
  const { outcome, copy } = useCopyText();
  const [notReady, setNotReady] = useState<string | null>(null);
  const boxId = useId();

  const onClick = (): void => {
    const result = reference();
    if ('notReady' in result) {
      setNotReady(result.notReady);
      return;
    }
    setNotReady(null);
    void copy(result.text);
  };

  const failedText = notReady === null && outcome.state === 'failed' ? outcome.text : null;
  const message = notReady ?? (outcome.state === 'copied' ? copiedMessage : outcome.state === 'failed' ? failedMessage : '');

  return (
    <div data-print="hide" className="contents">
      <Button variant="search" size="sm" onClick={onClick}>
        {label}
      </Button>
      <p role="status" className="text-meta text-ink">
        {message}
      </p>
      {failedText !== null && (
        <div className="w-full">
          <label htmlFor={boxId} className="block text-meta text-muted">
            Reference text
          </label>
          <textarea
            id={boxId}
            readOnly
            value={failedText}
            rows={failedText.split('\n').length}
            onFocus={(e: FocusEvent<HTMLTextAreaElement>) => e.currentTarget.select()}
            className="mt-1 w-full resize-none rounded border border-hairline bg-transparent p-2 font-mono text-meta text-ink"
          />
        </div>
      )}
    </div>
  );
}
