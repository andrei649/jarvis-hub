/** Reading a picture somebody picked, before it goes to the hub (H520).
 *  The hub checks and converts every other type itself; an SVG is a drawing, and the browser is
 *  what can draw it: loaded as an image it runs no script and fetches nothing. */
const SIDE = 1024; // the size a vision model is shown
const MAX_BYTES = 4 * 1024 * 1024;

export const isSvg = (file: Blob) => file.type === 'image/svg+xml';

export function rasterizeSvg(file: Blob): Promise<string> {
  const url = URL.createObjectURL(file);
  return new Promise<string>((resolve, reject) => {
    const image = new Image();
    const failed = () => reject(new Error('The SVG could not be drawn'));
    image.onerror = failed;
    image.onload = () => {
      try {
        const width = image.naturalWidth || SIDE, height = image.naturalHeight || SIDE;
        const scale = SIDE / Math.max(width, height);
        const canvas = document.createElement('canvas');
        canvas.width = Math.max(1, Math.round(width * scale));
        canvas.height = Math.max(1, Math.round(height * scale));
        const paint = canvas.getContext('2d');
        if (!paint) return failed();
        // A drawing without a background is seen on paper white, as on a page.
        paint.fillStyle = '#ffffff';
        paint.fillRect(0, 0, canvas.width, canvas.height);
        paint.drawImage(image, 0, 0, canvas.width, canvas.height);
        const data = canvas.toDataURL('image/png');
        if (!data.startsWith('data:image/png;base64,') || data.length * 3 / 4 > MAX_BYTES) return failed();
        resolve(data);
      } catch { failed(); }
    };
    image.src = url;
  }).finally(() => URL.revokeObjectURL(url));
}
