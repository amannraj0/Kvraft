// One hue per term, so entries written in different terms are easy to tell apart.
const TERM_HUES = [222, 170, 35, 275, 340, 135, 20, 195];
export const termColor = (term: number) => `hsl(${TERM_HUES[term % TERM_HUES.length]} 72% 56%)`;
