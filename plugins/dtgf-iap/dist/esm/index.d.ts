export interface DtgfIapPlugin {
    purchase(options: { productId: string }): Promise<void>;
    restore(): Promise<void>;
}
declare const DtgfIap: DtgfIapPlugin;
export { DtgfIap };
