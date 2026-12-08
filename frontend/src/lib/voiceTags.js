/** Remove speech-engine tags before showing tutor text on screen. */
export function stripVoiceTags(text = '') {
  return text.replace(/\[PAUSE:\s*\d+\]|\[WAIT\]/gi, '');
}
