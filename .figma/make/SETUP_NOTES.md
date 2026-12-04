# Initial import setup notes

Bootstrap is configured and passes `figma make verify-bootstrap`.

Deploy preview was explicitly skipped because this repository is a Flask
runtime application with API routes and does not produce a deployable static
output directory.

Figma deploy verification remains blocked for the same reason. The repository's
supported production target is Vercel, configured by `vercel.json`. Creating a
static adapter script would publish only the frontend assets and break the API,
admin, storage, and automation features. A future Figma deployment requires
migrating the application to a supported runtime adapter before adding
`.figma/make/deploy`.
