// Where it hurts (medvault/pains.py). `_l` and `_r` in an area's name are the patient's own left and right.

export type Figure = "male" | "female"
/** a point on the skin in metres on that figure, and which way the skin faces there */
export type Spot = { p: number[]; n: number[] }
export type Pain = {
  id: number; figure: Figure; region: string; name: string; spot: Spot | null
  level: number; levels: Record<string, number>; types: string[]; since: string; often: string; note: string
  /** the day it was gone, "" while it is there */
  ended: string
  /** all of it in a line */
  text: string
}
export type Pains = { pains: Pain[]; figure: Figure; areas: Record<Figure, Record<string, string>> }

export const TYPES = ["Aching", "Sharp", "Burning", "Throbbing", "Stabbing", "Cramping", "Tingling", "Numb"]
export const OFTEN = ["Constant", "Comes and goes", "Only with movement"]
export const strength = (n: number) => (n === 0 ? "No pain" : n < 4 ? "Mild" : n < 7 ? "Moderate" : n < 10 ? "Severe" : "Worst possible")
