import XCTest
@testable import CUAService

final class PlanArgumentValidationTests: XCTestCase {
    func raw(_ json: String) -> [String: Any] {
        try! JSONSerialization.jsonObject(with: Data(json.utf8)) as! [String: Any]
    }

    func assertRefused(_ json: String, _ file: StaticString = #filePath, _ line: UInt = #line) {
        XCTAssertNotNil(PlanArgumentValidation.validate(raw(json)), "accepted: \(json)", file: file, line: line)
    }

    func testMalformedChildFieldsRefused() {
        let bad = [
            #"{"click_count": "2"}"#, #"{"click_count": true}"#, #"{"click_count": 2.0}"#,
        ]
        for p in bad {
            assertRefused(#"{"app":"TextEdit","steps":[{"method":"wait","params":{"seconds":0}},{"method":"click","params":\#(p)}]}"#)
        }
        for p in [
            #"{"app": 5}"#, #"{"app": true}"#, #"{"disableDiff": "yes"}"#, #"{"disableDiff": 1}"#,
            #"{"includeElements": "yes"}"#, #"{"includeScreenshot": 1}"#, #"{"maxElements": "5"}"#,
            #"{"maxElements": 5.0}"#, #"{"maxElements": true}"#, #"{"raiseForInput": "no"}"#,
            #"{"includeElements": null}"#,
        ] {
            // Step 2 carries the bad field: the whole plan is refused before step 0.
            assertRefused(#"{"app":"TextEdit","steps":[{"method":"wait","params":{"seconds":0}},{"method":"get_app_state","params":\#(p)}]}"#)
        }
    }

    func testDirectAndLateStepValidationAgree() {
        let sample: [String: Any] = [
            "app": "Finder", "element_index": 1, "value": "x", "text": "x",
            "direction": "up", "key": "a", "from_x": 1, "from_y": 1, "to_x": 2, "to_y": 2,
        ]
        for method in PlanArgumentValidation.methods {
            var fields = ["app": ["  ", NSNull(), 1] as [Any]]
            if method == "click" { fields["click_count"] = [0, 4, true, "2", 1.5] }
            if method == "get_app_state" {
                for key in ["disableDiff", "includeElements", "includeScreenshot", "raiseForInput"] {
                    fields[key] = [1, "true", NSNull()]
                }
                fields["maxElements"] = [0, false, 2.5, "1"]
            }
            if PlanArgumentValidation.declares(method, "element_index") {
                fields["element_index"] = [Int.max]
            }
            for (key, values) in fields {
                for value in values {
                    var params = sample.filter { PlanArgumentValidation.declares(method, $0.key) }
                    params[key] = value
                    let child: [String: Any] = ["method": method, "params": params]
                    let plan: [String: Any] = ["app": "Finder", "steps": [["method": "wait"], child]]
                    XCTAssertTrue(PlanArgumentValidation.validateMethod(method, params)?.message.contains(".\(key)") == true, "\(method).\(key)=\(value)")
                    XCTAssertTrue(PlanArgumentValidation.validate(plan)?.message.contains("steps[1].params.\(key)") == true, "\(method).\(key)=\(value)")
                }
            }
        }
        assertRefused(#"{"app":"Finder","steps":[{"method":"wait","params":null}]}"#)
        XCTAssertNil(PlanArgumentValidation.integer(NSNumber(value: UInt64.max)))
        XCTAssertNotNil(PlanArgumentValidation.validateMethod("click", ["x": 1]))
        for count in 1...3 {
            XCTAssertNil(PlanArgumentValidation.validateMethod("click", ["click_count": count, "element_index": 0]))
        }
    }

    func testLateAndSkippedTargetsAreValidatedBeforeLaunch() {
        for (method, params) in [("click", [:]), ("click", ["label": " "]),
                                 ("open_item", ["path": "relative"]), ("open_item", ["url": "relative"]),
                                 ("open_item", ["path": "/tmp", "url": "file:///tmp"])] {
            let bad: [String: Any] = ["method": method, "params": params]
            let focus: [String: Any] = ["method": "get_app_state", "params": ["raiseForInput": true]]
            for steps in [[focus, bad], [bad, focus]] {
                for start in 0...1 {
                    XCTAssertNotNil(PlanArgumentValidation.validate(["app": "Finder", "steps": steps, "resume_from": start]))
                }
            }
        }
    }

    func testUnknownFieldsRefused() {
        assertRefused(#"{"app":"TextEdit","steps":[{"method":"wait","params":{"seconds":0,"bogus":1}}]}"#)
        assertRefused(#"{"app":"TextEdit","steps":[{"method":"wait","params":{},"bogus":1}]}"#)
        assertRefused(#"{"app":"TextEdit","steps":[{"method":"wait","params":{}}],"bogus":1}"#)
        XCTAssertNotNil(PlanArgumentValidation.validateMethod("click", ["app": "TextEdit", "bogus": 1]))
    }

    func testValidPlansAccepted() {
        XCTAssertNil(PlanArgumentValidation.validate(raw(#"{"app":"TextEdit","steps":[{"method":"wait","params":{"seconds":0.5}},{"method":"get_app_state","params":{"disableDiff":true,"maxElements":5}}],"resume_from":1}"#)))
        XCTAssertNil(PlanArgumentValidation.validate(raw(#"{"app":"TextEdit","steps":[{"method":"type_text","params":{"text":"x"}}],"runtimeContract":{"a":1}}"#)))
    }

    func testDecoderReadsOnlyDeclaredFields() {
        XCTAssertFalse(PlanArgumentValidation.declares("click", "seconds"))
        XCTAssertTrue(PlanArgumentValidation.declares("click", "click_count"))
        XCTAssertTrue(PlanArgumentValidation.declares("get_app_state", "raiseForInput"))
        XCTAssertTrue(PlanArgumentValidation.declares("list_apps", "anything"))
    }
}
