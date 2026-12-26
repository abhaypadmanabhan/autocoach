export interface DataCompany {
  name: string;
  /** What this company handles, worded to follow the name in a list. */
  handles: string;
  /** True when a student's file, or text taken from it, reaches this company. */
  getsUploads: boolean;
}

/** The one list of companies that handle student data. The privacy page and the consent screen both read it. */
export const DATA_COMPANIES: DataCompany[] = [
  { name: "Supabase", handles: "keeps your account, your files and our database.", getsUploads: true },
  { name: "Qdrant Cloud", handles: "keeps the search index of your document text.", getsUploads: true },
  {
    name: "OpenRouter",
    handles:
      "passes document text and your answers to the outside companies that run our AI models. This includes the text sent for search indexing.",
    getsUploads: true,
  },
  {
    name: "Langfuse",
    handles: "records how long AI calls take and what they cost. It gets no document or answer text from the live app.",
    getsUploads: false,
  },
  { name: "Sentry", handles: "receives error reports when something breaks.", getsUploads: false },
  { name: "PostHog", handles: "counts how the product is used.", getsUploads: false },
  { name: "Vercel", handles: "hosts the web app.", getsUploads: false },
  { name: "Railway", handles: "hosts the service behind the apps.", getsUploads: false },
];

/** The promise about AI companies, said the same way on the landing page, the privacy page and the consent screen. */
export const AI_PROMISE = "The outside AI companies keep nothing and may not train on your documents or answers.";
