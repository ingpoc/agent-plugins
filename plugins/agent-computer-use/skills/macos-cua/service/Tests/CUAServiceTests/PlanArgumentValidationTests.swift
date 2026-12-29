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
