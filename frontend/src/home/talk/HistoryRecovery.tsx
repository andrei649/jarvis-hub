import React, {useEffect, useRef, useState} from 'react';
import {noticesFrom} from '../../turn-notices';

export function historyProblem(event:unknown) {
  return noticesFrom(event).find(n => n.code === 'history_disk_full' || n.code === 'history_save_unconfirmed')?.code;
}

export type UnconfirmedExchange = {
  id:number; session:string; full:boolean; incomplete:boolean; question:string; reply:string;
};

// A focus refresh can replace the transcript. Keep these copies in the tab until dismissed.
export function useHistoryRecovery() {
  const [copies,setCopies] = useState<UnconfirmedExchange[]>([]);
  const pending = copies.length > 0;
  useEffect(() => {
    if (!pending) return;
    const warn = (event:BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = true; };
    window.addEventListener('beforeunload',warn);
    return () => window.removeEventListener('beforeunload',warn);
  }, [pending]);
  return [copies,setCopies] as const;
}

export function HistoryRecovery({items,ro,dismiss}:{
  items:UnconfirmedExchange[]; ro:boolean; dismiss:(id:number)=>void;
}) {
  if (!items.length) return null;
  return <div className="n-history-recovery">
    {items.map(item=><Exchange key={item.id} item={item} ro={ro} dismiss={()=>dismiss(item.id)}/>)}
  </div>;
}

function Exchange({item,ro,dismiss}:{item:UnconfirmedExchange;ro:boolean;dismiss:()=>void}) {
  const panel = useRef<HTMLElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { panel.current?.scrollIntoView?.({block:'center',inline:'nearest'}); }, []);
  const [result,setResult] = useState<'copied'|'manual'|null>(null);
  const text = [item.question,item.reply].filter(Boolean).join('\n\n');
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setResult('copied');
    } catch {
      field.current?.focus();
      field.current?.select();
      setResult('manual');
    }
  };
  return <section ref={panel} data-history-save-warning="">
    <div role="alert">
      <strong>{item.full
        ? (ro ? 'Salvare neconfirmată. Serverul Nerva a rămas fără spațiu.' : 'Save unconfirmed. The Nerva server ran out of space.')
        : (ro ? 'Nerva nu a putut confirma salvarea conversației.' : 'Nerva could not confirm a chat save.')}</strong>
      {item.incomplete && <p>{ro ? 'Răspunsul poate fi incomplet.' : 'The reply may be incomplete.'}</p>}
      <p>{ro
        ? 'Copiază textul înainte să reîncarci sau să închizi fila. Verifică istoricul și acțiunile executate înainte să retrimiți mesajul.'
        : 'Copy the text before reloading or closing this tab. Check saved history and completed actions before sending again.'}</p>
    </div>
    <label>{ro ? 'Text de păstrat' : 'Text to keep'}{item.session && <span title={item.session}> · {item.session.length > 18 ? '…' + item.session.slice(-12) : item.session}</span>}
      <textarea ref={field} readOnly rows={2} value={text} spellCheck={false}/>
    </label>
    <button type="button" className="n-btn" onClick={()=>void copy()}>{ro ? 'Copiază întrebarea și răspunsul' : 'Copy exchange'}</button>
    <button type="button" className="n-btn n-btn--bare" onClick={dismiss}>{ro ? 'Închide avertizarea' : 'Dismiss warning'}</button>
    {result && <p role="status">{result === 'copied' ? (ro ? 'Text copiat.' : 'Copied.') :
      (ro ? 'Copiază manual textul selectat.' : 'Copy the selected text manually.')}</p>}
  </section>;
}
