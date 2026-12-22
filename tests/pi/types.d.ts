// Pi gives extensions TypeBox's `Type` through this import as well; the package's own types leave it out.
import type { Type as TypeBox } from "typebox";
declare module "@earendil-works/pi-ai" {
	export const Type: typeof TypeBox;
}
