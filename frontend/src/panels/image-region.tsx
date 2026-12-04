import React, { useEffect, useRef, useState } from 'react';
import { referencePng, type ImageRegion } from '../api/images';
import './image-region.css';

type Source = { id: string; url: string; width: number; height: number; sha256: string };

function useSource(reference: string) {
  const [source, setSource] = useState<Source | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    setSource(null); setError(''); setLoading(false);
    if (!/^[a-f0-9]{32}$/.test(reference)) { setError('Enter one valid saved artifact ID to inspect its PNG.'); return; }
    const controller = new AbortController();
    let url = '';
    setLoading(true);
    referencePng(reference, controller.signal).then(result => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(result.blob);
      setSource({ id:reference, url, width: result.width, height: result.height, sha256: result.sha256 });
      setLoading(false);
    }).catch(error => {
      if (!controller.signal.aborted) {
        setError(error?.code === 'auth' ? 'Owner authentication is required to inspect this saved PNG.' : 'Saved source PNG is unavailable. Region editing is disabled.');
        setLoading(false);
      }
    });
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url); };
  }, [reference]);
  return { source: source?.id === reference ? source : null, error, loading };
}

function within(region: ImageRegion, source: Source) {
  return region.sha256 === source.sha256 && region.x >= 0 && region.y >= 0
    && region.width > 0 && region.height > 0
    && region.x + region.width <= source.width && region.y + region.height <= source.height;
}

function RegionImage({ source, region, interactive, onPointerDown, onPointerMove, onPointerUp }: {
  source: Source; region: ImageRegion | null; interactive?: boolean;
  onPointerDown?: React.PointerEventHandler<HTMLDivElement>;
  onPointerMove?: React.PointerEventHandler<HTMLDivElement>;
  onPointerUp?: React.PointerEventHandler<HTMLDivElement>;
}) {
  return <div className={'image-region-stage' + (interactive ? ' image-region-interactive' : '')}
    onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp} onPointerCancel={onPointerUp}>
    <img src={source.url} alt="Saved source image for region selection" width={source.width} height={source.height} draggable={false} />
    {region && within(region, source) && <div className="image-region-overlay" aria-hidden="true" style={{
      left:`${region.x/source.width*100}%`, top:`${region.y/source.height*100}%`,
      width:`${region.width/source.width*100}%`, height:`${region.height/source.height*100}%`,
    }} />}
  </div>;
}

export function ImageRegionEditor({ reference, region, onChange, onSource }: {
  reference: string; region: ImageRegion | null; onChange: (region: ImageRegion | null) => void; onSource: (sha256: string | null) => void;
}) {
  const { source, error, loading } = useSource(reference);
  const [draft, setDraft] = useState({x:'',y:'',width:'',height:''});
  const start = useRef<{x:number;y:number}|null>(null);
  useEffect(() => { onSource(source?.sha256 ?? null); }, [source?.sha256, onSource]);
  useEffect(() => { setDraft({x:'',y:'',width:'',height:''}); start.current = null; }, [reference]);
  const coords = (event: React.PointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (!source || !rect.width || !rect.height) return null;
    return {x:Math.min(source.width-1,Math.max(0,Math.floor((event.clientX-rect.left)/rect.width*source.width))),
      y:Math.min(source.height-1,Math.max(0,Math.floor((event.clientY-rect.top)/rect.height*source.height)))};
  };
  const select = (a:{x:number;y:number}, b:{x:number;y:number}) => {
    if (!source) return;
    const next = {x:Math.min(a.x,b.x),y:Math.min(a.y,b.y),width:Math.abs(a.x-b.x)+1,height:Math.abs(a.y-b.y)+1,sha256:source.sha256};
    setDraft({x:String(next.x),y:String(next.y),width:String(next.width),height:String(next.height)});
    onChange(next);
  };
  const setField = (field: 'x'|'y'|'width'|'height', value: string) => {
    const next = {...draft,[field]:value}; setDraft(next);
    if (!source || Object.values(next).some(v => !/^\d+$/.test(v))) {onChange(null);return;}
    const x=Number(next.x), y=Number(next.y), width=Number(next.width), height=Number(next.height);
    onChange(Number.isSafeInteger(x) && Number.isSafeInteger(y) && Number.isSafeInteger(width) && Number.isSafeInteger(height)
      && width > 0 && height > 0 && x+width <= source.width && y+height <= source.height
      ? {x,y,width,height,sha256:source.sha256} : null);
  };
  return <div className="image-region-editor">
    {loading && <p role="status">Loading saved PNG for region selection…</p>}
    {error && <p role="alert">{error}</p>}
    {source && <>
      <p>Source: {source.width} × {source.height} original pixels. Drag a rectangle or enter its coordinates.</p>
      <RegionImage source={source} region={region} interactive onPointerDown={event => {
        const point=coords(event); if (!point) return; start.current=point; event.currentTarget.setPointerCapture(event.pointerId); select(point,point);
      }} onPointerMove={event => {if (start.current) {const point=coords(event);if (point) select(start.current,point);}}}
        onPointerUp={event => {if (start.current) {const point=coords(event);if (point) select(start.current,point);start.current=null; if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);}}} />
      <div className="image-region-fields">{(['x','y','width','height'] as const).map(field => <label key={field}>
        {field === 'x' ? 'X from left' : field === 'y' ? 'Y from top' : field === 'width' ? 'Region width' : 'Region height'}
        <input aria-label={field === 'x' ? 'Region X' : field === 'y' ? 'Region Y' : field === 'width' ? 'Region width' : 'Region height'}
          type="number" min={field === 'x'||field === 'y' ? 0 : 1} max={field === 'x'||field === 'width' ? source.width : source.height}
          step={1} value={draft[field]} onChange={event => setField(field,event.target.value)} />
      </label>)}</div>
      <p role="status">{region && within(region,source) ? `Selected: x ${region.x}, y ${region.y}, ${region.width} × ${region.height} pixels; ends at ${region.x+region.width}, ${region.y+region.height} (exclusive).`
        : 'Select a valid rectangle within the saved PNG to enable the proposal.'}</p>
    </>}
  </div>;
}

export function ImageRegionProof({ reference, region }: { reference: string; region: ImageRegion }) {
  const {source,error,loading} = useSource(reference);
  if (loading || (!source && !error)) return <p role="status">Verifying saved PNG and intended region…</p>;
  if (error || !source) return <p role="alert">Source image unavailable; the selected region cannot be verified. {error}</p>;
  if (!within(region,source)) return <p role="alert">Source image changed or selected region is out of bounds. Refresh and review this proposal before approval.</p>;
  return <figure className="image-region-proof">
    <RegionImage source={source} region={region} />
    <figcaption>Intended region: x {region.x}, y {region.y}, {region.width} × {region.height} pixels of {source.width} × {source.height}; ends at {region.x+region.width}, {region.y+region.height} (exclusive). Source SHA-256 verified.</figcaption>
  </figure>;
}
