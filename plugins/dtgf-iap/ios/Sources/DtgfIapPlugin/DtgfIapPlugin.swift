import Foundation
import Capacitor
import StoreKit

/// DTGF Social — StoreKit bridge for the Capacitor shell.
///
/// Implements the window.DTGFIAP contract the web layer already calls
/// (see the shim injected by src/views.js on dtgfsocial.com, which maps
/// window.DTGFIAP.purchase/restore onto Capacitor.Plugins.DtgfIap):
///
///   purchase(productId) — run the StoreKit purchase, then POST
///       { productId, transactionId, receiptData } to
///       https://dtgfsocial.com/api/iap/verify with the web view's
///       session cookies, exactly as src/iap.js on the server expects
///       (legacy verifyReceipt flow; the server grants the membership
///       onto the signed-in member's account, idempotent by
///       transaction id).
///   restore() — StoreKit restore; every restored transaction goes
///       through the same verify POST, so the server re-grants.
///
/// On a confirmed grant the page reloads so the member sees their
/// membership active. On any failure the member gets a plain alert.
/// StoreKit 1 is used deliberately: the server validates the classic
/// base64 app receipt, and SK1 hands us exactly that receipt.
@objc(DtgfIapPlugin)
public class DtgfIapPlugin: CAPPlugin, CAPBridgedPlugin,
    SKProductsRequestDelegate, SKPaymentTransactionObserver, SKRequestDelegate {

    public let identifier = "DtgfIapPlugin"
    public let jsName = "DtgfIap"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "purchase", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "restore", returnType: CAPPluginReturnPromise)
    ]

    private let verifyURL = URL(string: "https://dtgfsocial.com/api/iap/verify")!
    private var productsRequest: SKProductsRequest?
    private var receiptRefreshRequest: SKReceiptRefreshRequest?
    private var pendingPurchaseCall: CAPPluginCall?
    private var pendingProductId: String?
    private var isRestoring = false
    private var restoreSawGrant = false
    private var restoreCall: CAPPluginCall?
    /// Transactions waiting on a receipt refresh, keyed by transaction id.
    private var receiptWaiters: [String: SKPaymentTransaction] = [:]

    override public func load() {
        SKPaymentQueue.default().add(self)
    }

    deinit {
        SKPaymentQueue.default().remove(self)
    }

    // MARK: - Plugin methods (called from the web layer via the shim)

    @objc func purchase(_ call: CAPPluginCall) {
        guard let productId = call.getString("productId"), !productId.isEmpty else {
            call.reject("Missing productId")
            return
        }
        guard SKPaymentQueue.canMakePayments() else {
            alert("Purchases are not allowed on this device.")
            call.reject("Payments not allowed on this device")
            return
        }
        if pendingPurchaseCall != nil {
            call.reject("A purchase is already in progress")
            return
        }
        pendingPurchaseCall = call
        pendingProductId = productId
        let request = SKProductsRequest(productIdentifiers: [productId])
        request.delegate = self
        productsRequest = request
        request.start()
    }

    @objc func restore(_ call: CAPPluginCall) {
        if isRestoring {
            call.reject("A restore is already in progress")
            return
        }
        isRestoring = true
        restoreSawGrant = false
        restoreCall = call
        SKPaymentQueue.default().restoreCompletedTransactions()
    }

    // MARK: - SKProductsRequestDelegate

    public func productsRequest(_ request: SKProductsRequest, didReceive response: SKProductsResponse) {
        guard let productId = pendingProductId else { return }
        guard let product = response.products.first(where: { $0.productIdentifier == productId }) else {
            alert("That membership option is not available right now. Please try again later.")
            pendingPurchaseCall?.reject("Product not found: \(productId)")
            pendingPurchaseCall = nil
            pendingProductId = nil
            return
        }
        let payment = SKPayment(product: product)
        SKPaymentQueue.default().add(payment)
    }

    public func request(_ request: SKRequest, didFailWithError error: Error) {
        if request is SKProductsRequest {
            alert("We could not reach the App Store. Check your connection and try again.")
            pendingPurchaseCall?.reject("StoreKit request failed: \(error.localizedDescription)")
            pendingPurchaseCall = nil
            pendingProductId = nil
        } else if request is SKReceiptRefreshRequest {
            // Receipt refresh failed: fail every waiter honestly.
            receiptRefreshRequest = nil
            for (_, txn) in receiptWaiters {
                finishWithAlert(txn, message: "Apple could not provide your receipt. Open Membership and tap Restore Purchases to finish setting up your membership.")
            }
            receiptWaiters.removeAll()
        }
    }

    // MARK: - SKPaymentTransactionObserver

    public func paymentQueue(_ queue: SKPaymentQueue, updatedTransactions transactions: [SKPaymentTransaction]) {
        for txn in transactions {
            switch txn.transactionState {
            case .purchased, .restored:
                verifyAndFinish(txn)
            case .failed:
                SKPaymentQueue.default().finishTransaction(txn)
                if let skError = txn.error as? SKError, skError.code == .paymentCancelled {
                    pendingPurchaseCall?.reject("Purchase cancelled")
                } else {
                    alert("The purchase did not go through. You have not been charged.")
                    pendingPurchaseCall?.reject("Purchase failed: \(txn.error?.localizedDescription ?? "unknown")")
                }
                if pendingProductId == txn.payment.productIdentifier {
                    pendingPurchaseCall = nil
                    pendingProductId = nil
                }
            case .purchasing, .deferred:
                break
            @unknown default:
                break
            }
        }
    }

    public func paymentQueueRestoreCompletedTransactionsFinished(_ queue: SKPaymentQueue) {
        let saw = restoreSawGrant
        isRestoring = false
        if saw {
            restoreCall?.resolve()
            reloadPage()
        } else {
            alert("No previous purchases were found for your Apple ID.")
            restoreCall?.resolve()
        }
        restoreCall = nil
    }

    public func paymentQueue(_ queue: SKPaymentQueue, restoreCompletedTransactionsFailedWithError error: Error) {
        isRestoring = false
        alert("Restore did not finish. Check your connection and try again.")
        restoreCall?.reject("Restore failed: \(error.localizedDescription)")
        restoreCall = nil
    }

    // MARK: - Receipt + server verification

    /// Read the app receipt; if it is missing (fresh install / sandbox),
    /// ask StoreKit to refresh it and retry when the refresh lands.
    private func verifyAndFinish(_ txn: SKPaymentTransaction) {
        if let receipt = appReceiptBase64() {
            postVerify(txn, receiptBase64: receipt)
        } else {
            receiptWaiters[txn.transactionIdentifier ?? UUID().uuidString] = txn
            let refresh = SKReceiptRefreshRequest()
            refresh.delegate = self
            // Retain the request (same pattern as productsRequest above):
            // its delegate is weak and nothing else keeps it alive, so a
            // local would be freed before the refresh could finish.
            receiptRefreshRequest = refresh
            refresh.start()
        }
    }

    public func requestDidFinish(_ request: SKRequest) {
        guard request is SKReceiptRefreshRequest else { return }
        receiptRefreshRequest = nil
        let waiters = receiptWaiters
        receiptWaiters.removeAll()
        if let receipt = appReceiptBase64() {
            for (_, txn) in waiters { postVerify(txn, receiptBase64: receipt) }
        } else {
            for (_, txn) in waiters {
                finishWithAlert(txn, message: "Apple could not provide your receipt. Open Membership and tap Restore Purchases to finish setting up your membership.")
            }
        }
    }

    private func appReceiptBase64() -> String? {
        guard let url = Bundle.main.appStoreReceiptURL,
              let data = try? Data(contentsOf: url), !data.isEmpty else { return nil }
        return data.base64EncodedString()
    }

    private func postVerify(_ txn: SKPaymentTransaction, receiptBase64: String) {
        let productId = txn.payment.productIdentifier
        let transactionId = txn.transactionIdentifier ?? ""
        let wasRestore = isRestoring || txn.transactionState == .restored

        func send(cookieHeader: String?) {
            var req = URLRequest(url: self.verifyURL)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            if let cookieHeader = cookieHeader, !cookieHeader.isEmpty {
                req.setValue(cookieHeader, forHTTPHeaderField: "Cookie")
            }
            req.httpBody = try? JSONSerialization.data(withJSONObject: [
                "productId": productId,
                "transactionId": transactionId,
                "receiptData": receiptBase64
            ])
            URLSession.shared.dataTask(with: req) { data, response, _ in
                let http = (response as? HTTPURLResponse)?.statusCode ?? 0
                var ok = false
                if http == 200, let data = data,
                   let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    ok = (json["ok"] as? Bool) == true
                }
                DispatchQueue.main.async {
                    SKPaymentQueue.default().finishTransaction(txn)
                    if ok {
                        if wasRestore {
                            self.restoreSawGrant = true
                            if !self.isRestoring { self.reloadPage() }
                        } else {
                            self.pendingPurchaseCall?.resolve()
                            self.pendingPurchaseCall = nil
                            self.pendingProductId = nil
                            self.reloadPage()
                        }
                    } else {
                        // Apple has the money; the receipt stays valid and
                        // Restore re-posts it. Never claim success.
                        if wasRestore {
                            self.restoreSawGrant = self.restoreSawGrant || false
                        } else {
                            self.pendingPurchaseCall?.reject("Verification failed (HTTP \(http))")
                            self.pendingPurchaseCall = nil
                            self.pendingProductId = nil
                        }
                        self.alert("Apple completed your purchase, but we could not confirm it yet. Open Membership and tap Restore Purchases — your membership will turn on, and you will not be charged again.")
                    }
                }
            }.resume()
        }

        // The member's session cookie lives in the web view's cookie
        // store; forward every dtgfsocial.com cookie on the verify POST.
        if let store = bridge?.webView?.configuration.websiteDataStore.httpCookieStore {
            store.getAllCookies { cookies in
                let matching = cookies.filter { cookie in
                    cookie.domain == "dtgfsocial.com" || cookie.domain.hasSuffix(".dtgfsocial.com")
                }
                let header = matching.map { "\($0.name)=\($0.value)" }.joined(separator: "; ")
                send(cookieHeader: header.isEmpty ? nil : header)
            }
        } else {
            send(cookieHeader: nil)
        }
    }

    private func finishWithAlert(_ txn: SKPaymentTransaction, message: String) {
        DispatchQueue.main.async {
            SKPaymentQueue.default().finishTransaction(txn)
            if self.pendingProductId == txn.payment.productIdentifier {
                self.pendingPurchaseCall?.reject(message)
                self.pendingPurchaseCall = nil
                self.pendingProductId = nil
            }
            self.alert(message)
        }
    }

    // MARK: - Page helpers

    private func reloadPage() {
        DispatchQueue.main.async {
            self.bridge?.webView?.evaluateJavaScript("window.location.reload()", completionHandler: nil)
        }
    }

    private func alert(_ message: String) {
        DispatchQueue.main.async {
            guard let json = try? JSONSerialization.data(withJSONObject: [message]),
                  let text = String(data: json, encoding: .utf8) else { return }
            self.bridge?.webView?.evaluateJavaScript("window.alert(\(text)[0])", completionHandler: nil)
        }
    }
}
